"""Conservative offline retention cleanup. Dry run unless explicitly applied."""
from datetime import timedelta
from pathlib import Path
import csv

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction, connection
from django.db.models import OuterRef, Subquery, Q
from django.db.models.functions import Coalesce
from django.utils import timezone

from gps_tracker.models import GPSLocation, GPSDeviceStatus, GPSDeviceLog, ArchivedRecord
from .archive_gps import (GPS_RETENTION_DAYS, HEARTBEAT_RETENTION_DAYS,
                          DIAGNOSTIC_RETENTION_DAYS, IMPORTANT_LOG_RETENTION_DAYS, POWER_EVENTS)
from .restore_gps import read_verified


def candidates(now):
    gps_cutoff = now - timedelta(days=GPS_RETENTION_DAYS)
    latest = GPSLocation.objects.filter(truck_id=OuterRef('truck_id')).annotate(
        event_time=Coalesce('recorded_at', 'timestamp')).order_by('-event_time', '-id').values('id')[:1]
    gps = GPSLocation.objects.annotate(event_time=Coalesce('recorded_at', 'timestamp')).filter(
        event_time__lt=gps_cutoff, timestamp__lt=gps_cutoff).exclude(pk=Subquery(latest))
    latest_status = GPSDeviceStatus.objects.filter(truck_id=OuterRef('truck_id')).order_by('-timestamp', '-id').values('id')[:1]
    heartbeat = GPSDeviceStatus.objects.filter(timestamp__lt=now-timedelta(days=HEARTBEAT_RETENTION_DAYS)).exclude(pk=Subquery(latest_status))
    important = Q(event__in=POWER_EVENTS) | Q(level__in=['ERROR', 'WARNING'])
    routine = GPSDeviceLog.objects.filter(timestamp__lt=now-timedelta(days=DIAGNOSTIC_RETENTION_DAYS)).exclude(important)
    logs = GPSDeviceLog.objects.filter(timestamp__lt=now-timedelta(days=IMPORTANT_LOG_RETENTION_DAYS))
    return [('gps_locations', gps), ('power_events', logs.filter(event__in=POWER_EVENTS)),
            ('error_logs', logs.filter(level__in=['ERROR','WARNING']).exclude(event__in=POWER_EVENTS)),
            ('heartbeats', heartbeat), ('routine_logs', routine)]


class Command(BaseCommand):
    help = 'Verify exact archived copies before offline retention cleanup. Dry run by default.'

    def add_arguments(self, parser):
        parser.add_argument('--output', default=None)
        parser.add_argument('--apply', action='store_true')
        parser.add_argument('--offline-confirmed', action='store_true', help='Confirm all other database/archive writers are stopped and backup exists.')

    def handle(self, *args, **options):
        apply = options['apply']
        if apply and not options['offline_confirmed']:
            raise CommandError('Apply requires --offline-confirmed. Stop all other writers and back up first.')
        configured = getattr(settings, 'GPS_ARCHIVE_ROOT', None)
        root_value = options['output'] or configured
        if root_value is None:
            raise CommandError('Configure GPS_ARCHIVE_ROOT or pass --output.')
        root = Path(root_value).resolve()
        if configured is not None and root != Path(configured).resolve():
            raise CommandError('Archive root differs from GPS_ARCHIVE_ROOT.')
        if not root.is_dir():
            raise CommandError('Archive root does not exist.')
        if apply and connection.vendor != 'sqlite':
            raise CommandError('This offline cleanup implementation is restricted to SQLite.')
        self.stdout.write('MODE: ' + ('OFFLINE CLEANUP' if apply else 'DRY RUN'))
        try:
            with transaction.atomic():
                plans = []
                cache = {}
                for category, query in candidates(timezone.now()):
                    model = query.model
                    fields = [f.attname for f in model._meta.concrete_fields]
                    ids = []
                    for row in query.order_by('pk').values(*fields).iterator(chunk_size=1000):
                        pk = row['id']
                        if category not in ('heartbeats', 'routine_logs'):
                            entry = ArchivedRecord.objects.select_related('batch').filter(model_label=model._meta.label, source_id=pk).first()
                            if entry is None or not entry.batch.verified:
                                raise CommandError(f'{category} #{pk} has no verified archive. Run archive first.')
                            batch = entry.batch
                            if batch.category != category or batch.model_label != model._meta.label or batch.format_version != 2:
                                raise CommandError(f'Archive category/schema mismatch for #{pk}.')
                            if batch.pk not in cache:
                                _, rows = read_verified(batch, root, model)
                                cache[batch.pk] = {r['id']: r for r in rows}
                            if cache[batch.pk].get(pk) != row:
                                raise CommandError(f'{category} #{pk} changed after archiving; cleanup refused.')
                        ids.append(pk)
                    plans.append((category, model, ids))
                    self.stdout.write(f'{category}: {len(ids)} eligible')
                total = sum(len(ids) for _, _, ids in plans)
                if apply:
                    for category, model, ids in plans:
                        for start in range(0, len(ids), 500):
                            chunk = ids[start:start+500]
                            count, breakdown = model.objects.filter(pk__in=chunk).delete()
                            if count != len(chunk) or breakdown.get(model._meta.label, 0) != len(chunk):
                                raise CommandError('Unexpected deletion count or cascade; rolling back.')
                self.stdout.write(f'Total eligible: {total}')
            self.stdout.write(f'Deleted: {total if apply else 0}')
        except (OSError, ValueError, TypeError, KeyError, EOFError, csv.Error) as exc:
            raise CommandError(f'Cleanup refused: {exc}') from exc
