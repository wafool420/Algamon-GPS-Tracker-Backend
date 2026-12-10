from datetime import timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone
from django.db.models.query import QuerySet
from gps_tracker.models import GPSLocation, GPSDeviceStatus, GPSDeviceLog, ArchivedRecord
from gps_tracker.management.commands.archive_gps import write_archive, register_archive

class CleanupTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        settings = override_settings(GPS_ARCHIVE_ROOT=self.root)
        settings.enable()
        self.addCleanup(settings.disable)
        self.old = timezone.now() - timedelta(days=120)
        self.gps = GPSLocation.objects.create(truck_id='CLEAN', latitude=1, longitude=2, recorded_at=self.old)
        GPSLocation.objects.filter(pk=self.gps.pk).update(timestamp=self.old)
        self.latest = GPSLocation.objects.create(truck_id='CLEAN', latitude=2, longitude=3)
        self.inactive = GPSLocation.objects.create(truck_id='INACTIVE', latitude=1, longitude=2, recorded_at=self.old)
        GPSLocation.objects.filter(pk=self.inactive.pk).update(timestamp=self.old)
        self.heartbeat = GPSDeviceStatus.objects.create(truck_id='CLEAN', status='gps_fixed')
        GPSDeviceStatus.objects.filter(pk=self.heartbeat.pk).update(timestamp=self.old)
        self.latest_hb = GPSDeviceStatus.objects.create(truck_id='CLEAN', status='gps_fixed')
        self.routine = self.log('INFO','ROUTINE')
        self.power = self.log('INFO','USB_POWER_ON')
        self.error = self.log('ERROR','MODEM_ERROR')
        self.meta = []
        for obj, category in [(self.gps,'gps_locations'),(self.power,'power_events'),(self.error,'error_logs')]:
            meta = write_archive(type(obj).objects.filter(pk=obj.pk), category, self.root)
            register_archive(meta, self.root)
            self.meta.append(meta)
    def log(self, level, event):
        obj = GPSDeviceLog.objects.create(truck_id='CLEAN', level=level,event=event,message='test')
        GPSDeviceLog.objects.filter(pk=obj.pk).update(timestamp=self.old)
        return obj
    def run_cleanup(self, apply=False, confirmed=True):
        out=StringIO()
        call_command('cleanup_gps', output=str(self.root), apply=apply, offline_confirmed=confirmed, stdout=out)
        return out.getvalue()
    def test_dry_run(self):
        self.assertIn('Total eligible: 5',self.run_cleanup())
        self.assertEqual(GPSLocation.objects.count(),3)
        self.assertEqual(GPSDeviceLog.objects.count(),3)
    def test_apply_and_repeat(self):
        self.assertIn('Deleted: 5', self.run_cleanup(True))
        self.assertEqual(set(GPSLocation.objects.values_list('pk',flat=True)),{self.latest.pk,self.inactive.pk})
        self.assertEqual(list(GPSDeviceStatus.objects.values_list('pk',flat=True)),[self.latest_hb.pk])
        self.assertFalse(GPSDeviceLog.objects.exists())
        self.assertEqual(ArchivedRecord.objects.count(),3)
        self.assertIn('Deleted: 0', self.run_cleanup(True))
    def test_requires_confirmation(self):
        with self.assertRaises(CommandError): self.run_cleanup(True,False)
    def test_corruption_aborts(self):
        m=self.meta[-1]
        with (self.root/m['category']/m['filename']).open('ab') as f: f.write(b'corrupt')
        with self.assertRaises(CommandError): self.run_cleanup(True)
        self.assertEqual(GPSLocation.objects.count(),3)
        self.assertEqual(GPSDeviceLog.objects.count(),3)
    def test_changed_source_aborts(self):
        GPSLocation.objects.filter(pk=self.gps.pk).update(recovered_from_storage=True)
        with self.assertRaises(CommandError): self.run_cleanup(True)
        self.assertEqual(GPSLocation.objects.count(),3)
    def test_unindexed_aborts(self):
        ArchivedRecord.objects.filter(model_label=GPSLocation._meta.label).delete()
        with self.assertRaises(CommandError): self.run_cleanup(True)
        self.assertEqual(GPSLocation.objects.count(),3)
    def test_rollback_on_delete_failure(self):
        original=QuerySet.delete
        def fail(query):
            if query.model is GPSDeviceLog: raise CommandError('Simulated deletion failure')
            return original(query)
        with patch.object(QuerySet,'delete',fail):
            with self.assertRaises(CommandError): self.run_cleanup(True)
        self.assertEqual(GPSLocation.objects.count(),3)
        self.assertEqual(GPSDeviceLog.objects.count(),3)
