from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from django.db.models.functions import Coalesce
from django.test import TestCase, override_settings
from django.utils import timezone

from .models import GPSLocation, GPSDeviceLog
from .archive_history import history_page, archived_days, ArchiveHistoryError
from .management.commands.archive_gps import write_archive, register_archive


class ArchiveHistoryTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        config = override_settings(GPS_ARCHIVE_ROOT=self.root)
        config.enable()
        self.addCleanup(config.disable)
        self.old = timezone.now() - timedelta(days=120)
        self.truck = 'HISTORY-TEST'

    def gps(self, seconds=0, truck=None):
        return GPSLocation.objects.create(truck_id=truck or self.truck,
            latitude=9.7, longitude=125.4, recorded_at=self.old + timedelta(seconds=seconds))

    def archive(self, obj, category, remove=True):
        query = type(obj).objects.filter(pk=obj.pk)
        meta = write_archive(query, category, self.root)
        register_archive(meta, self.root)
        if remove:
            query.delete()
        return self.root / category / meta['filename']

    def page(self, offset=0, limit=100, **kwargs):
        query = GPSLocation.objects.filter(truck_id=self.truck).annotate(event_time=Coalesce('recorded_at','timestamp'))
        if kwargs.get('start') is not None:
            query = query.filter(event_time__gte=kwargs['start'])
        if kwargs.get('end') is not None:
            query = query.filter(event_time__lt=kwargs['end'])
        return history_page(query, 'gps_locations', self.truck, offset, limit, **kwargs)

    def test_merge_and_pagination(self):
        a = self.gps(); b = self.gps(1); c = self.gps(2)
        self.archive(b, 'gps_locations')
        rows, total = self.page(limit=2)
        self.assertEqual((total, [r.pk for r in rows]), (3, [a.pk,b.pk]))
        rows, total = self.page(offset=2, limit=2)
        self.assertEqual([r.pk for r in rows], [c.pk])
        self.assertEqual(GPSLocation.objects.count(), 2)

    def test_active_priority(self):
        a = self.gps(); self.archive(a,'gps_locations',remove=False)
        GPSLocation.objects.filter(pk=a.pk).update(recovered_from_storage=True)
        rows, total = self.page()
        self.assertEqual(total,1)
        self.assertTrue(rows[0].recovered_from_storage)

    def test_dates_and_truck_isolation(self):
        a = self.gps(); self.archive(a,'gps_locations')
        b = self.gps(1,truck='OTHER'); self.archive(b,'gps_locations')
        tz = ZoneInfo('Asia/Manila')
        self.assertEqual(archived_days(GPSLocation,'gps_locations',self.truck,tz), {self.old.astimezone(tz).date()})
        rows,total = self.page(start=self.old-timedelta(seconds=1),end=self.old+timedelta(seconds=1))
        self.assertEqual((total,[r.pk for r in rows]),(1,[a.pk]))
        self.assertEqual(self.page(start=self.old+timedelta(seconds=2))[1],0)

    def test_archived_power_events(self):
        a = GPSDeviceLog.objects.create(truck_id=self.truck,level='INFO',event='USB_POWER_ON',message='(initial state)')
        self.archive(a,'power_events')
        query = GPSDeviceLog.objects.filter(truck_id=self.truck).annotate(event_time=Coalesce('timestamp','timestamp'))
        rows,total = history_page(query,'power_events',self.truck,0,10,reverse=True)
        self.assertEqual((total,rows[0].pk,rows[0].message),(1,a.pk,'(initial state)'))

    def test_corruption_fails_closed(self):
        a = self.gps(); path = self.archive(a,'gps_locations')
        with path.open('ab') as f:
            f.write(b'corrupt')
        with self.assertRaises(ArchiveHistoryError):
            self.page()
