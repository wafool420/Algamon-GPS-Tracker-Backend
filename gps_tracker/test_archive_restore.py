"""Isolated restoration tests using real V2 archive files."""
from datetime import timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

from gps_tracker.models import GPSLocation, GPSDeviceLog
from gps_tracker.management.commands.archive_gps import write_archive, register_archive


class ArchiveRestoreTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.old = timezone.now() - timedelta(days=120)

    def archive(self, model, category, **values):
        obj = model.objects.create(**values)
        model.objects.filter(pk=obj.pk).update(timestamp=self.old)
        query = model.objects.filter(pk=obj.pk)
        original = query.values().get()
        meta = write_archive(query, category, self.root)
        register_archive(meta, self.root)
        return original, meta

    def gps(self):
        return self.archive(GPSLocation, 'gps_locations', truck_id='RESTORE-TEST',
                            latitude=9.789, longitude=125.495, satellites=None,
                            hdop=None, speed=0, recorded_at=self.old,
                            recovered_from_storage=True)

    def run_restore(self, meta, apply=True):
        out = StringIO()
        call_command('restore_gps', batch=meta['batch_id'], output=str(self.root),
                     apply=apply, stdout=out)
        return out.getvalue()

    def test_restore_missing_gps(self):
        original, meta = self.gps()
        GPSLocation.objects.filter(pk=original['id']).delete()
        self.assertIn('Missing records: 1', self.run_restore(meta, apply=False))
        self.assertFalse(GPSLocation.objects.exists())
        self.run_restore(meta)
        self.assertEqual(GPSLocation.objects.values().get(), original)

    def test_restore_power_event(self):
        original, meta = self.archive(GPSDeviceLog, 'power_events', truck_id='RESTORE-TEST',
                                      level='INFO', event='USB_POWER_ON', message='',
                                      uptime_ms=0, satellites=None)
        GPSDeviceLog.objects.filter(pk=original['id']).delete()
        self.run_restore(meta)
        self.assertEqual(GPSDeviceLog.objects.values().get(), original)

    def test_restore_error_log(self):
        original, meta = self.archive(GPSDeviceLog, 'error_logs', truck_id='RESTORE-TEST',
                                      level='ERROR', event='MODEM_ERROR',
                                      message='Network, "offline"\nRetry', uptime_ms=None, satellites=0)
        GPSDeviceLog.objects.filter(pk=original['id']).delete()
        self.run_restore(meta)
        self.assertEqual(GPSDeviceLog.objects.values().get(), original)

    def test_repeat_restoration(self):
        original, meta = self.gps()
        GPSLocation.objects.filter(pk=original['id']).delete()
        self.run_restore(meta)
        self.assertIn('Already identical: 1', self.run_restore(meta))
        self.assertEqual(GPSLocation.objects.count(), 1)

    def test_corrupt_archive_rejected(self):
        original, meta = self.gps()
        GPSLocation.objects.filter(pk=original['id']).delete()
        path = self.root / meta['category'] / meta['filename']
        with path.open('ab') as stream:
            stream.write(b'corrupt')
        with self.assertRaises(CommandError):
            self.run_restore(meta)
        self.assertFalse(GPSLocation.objects.exists())

    def test_conflicting_record_not_overwritten(self):
        original, meta = self.gps()
        GPSLocation.objects.filter(pk=original['id']).update(latitude=10.0)
        with self.assertRaises(CommandError):
            self.run_restore(meta)
        self.assertEqual(GPSLocation.objects.get().latitude, 10.0)
        self.assertEqual(GPSLocation.objects.count(), 1)

    def test_transaction_rollback_on_second_insert_failure(self):
        first = GPSLocation.objects.create(truck_id='ROLLBACK', latitude=1, longitude=2, recorded_at=self.old)
        second = GPSLocation.objects.create(truck_id='ROLLBACK', latitude=3, longitude=4,
                                            recorded_at=self.old + timedelta(seconds=1))
        query = GPSLocation.objects.filter(pk__in=[first.pk, second.pk])
        query.update(timestamp=self.old)
        meta = write_archive(query, 'gps_locations', self.root)
        register_archive(meta, self.root)
        query.delete()
        real_save = GPSLocation.save_base
        calls = []
        def fail_second(instance, *args, **kwargs):
            calls.append(instance.pk)
            if len(calls) == 2:
                raise CommandError('Simulated second insertion failure')
            return real_save(instance, *args, **kwargs)
        with patch.object(GPSLocation, 'save_base', fail_second):
            with self.assertRaisesMessage(CommandError, 'Simulated second insertion failure'):
                self.run_restore(meta)
        self.assertEqual(len(calls), 2)
        self.assertFalse(GPSLocation.objects.exists())
