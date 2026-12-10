"""Verify and optionally restore one indexed V2 archive. Never deletes rows."""
import csv
import gzip
import hashlib
import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction, IntegrityError
from django.core.management.color import no_style
from django.db import connection

from gps_tracker.models import ArchiveBatch, ArchivedRecord, GPSLocation, GPSDeviceLog
from .archive_gps import decode_cell, encode_cell


MODELS = {'gps_locations': GPSLocation, 'power_events': GPSDeviceLog,
          'error_logs': GPSDeviceLog}


def read_verified(batch, root, model):
    path = (root / batch.file_path).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise CommandError('Archive missing or outside archive root.')
    manifest = json.loads(Path(str(path) + '.json').read_text(encoding='utf-8'))
    fields = [f.attname for f in model._meta.concrete_fields]
    schema = [{'name': f.attname, 'type': f.get_internal_type(),
               'null': f.null, 'primary_key': f.primary_key}
              for f in model._meta.concrete_fields]
    expected = dict(batch_id=batch.batch_id, category=batch.category,
                    model=batch.model_label, filename=path.name,
                    records=batch.record_count, sha256=batch.sha256,
                    content_sha256=batch.content_sha256,
                    compressed_bytes=batch.compressed_bytes,
                    format_version=2, cell_encoding='tagged-json-v1',
                    fields=fields, field_schema=schema, verified=True)
    if any(manifest.get(k) != v for k, v in expected.items()):
        raise CommandError('Manifest or current model schema mismatch.')
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024*1024), b''):
            digest.update(chunk)
    if digest.hexdigest() != batch.sha256 or path.stat().st_size != batch.compressed_bytes:
        raise CommandError('Compressed file integrity check failed.')
    index = {r.source_id: (r.model_label, r.truck_id, r.recorded_at, r.event_time)
             for r in ArchivedRecord.objects.filter(batch=batch)}
    rows = []
    seen = set()
    content = hashlib.sha256()
    with gzip.open(path, 'rt', encoding='utf-8', newline='') as stream:
        reader = csv.reader(stream)
        if next(reader, None) != fields:
            raise CommandError('CSV header mismatch.')
        for cells in reader:
            if len(cells) != len(fields):
                raise CommandError('Invalid CSV row.')
            content.update(json.dumps(cells, ensure_ascii=False).encode('utf-8') + b'\n')
            values = list(map(decode_cell, cells))
            if list(map(encode_cell, values)) != cells:
                raise CommandError('Cell round-trip mismatch.')
            row = dict(zip(fields, values))
            pk = row['id']
            recorded = row.get('recorded_at')
            if pk in seen or index.get(pk) != (batch.model_label, row['truck_id'], recorded, recorded or row['timestamp']):
                raise CommandError(f'Archive index mismatch for source ID {pk}.')
            seen.add(pk)
            rows.append(row)
    if len(rows) != batch.record_count or seen != set(index) or content.hexdigest() != batch.content_sha256:
        raise CommandError('Archive record count, index or content checksum mismatch.')
    return fields, rows


class Command(BaseCommand):
    help = 'Verify or restore one indexed V2 GPS archive. Dry run by default.'

    def add_arguments(self, parser):
        parser.add_argument('--batch', required=True)
        parser.add_argument('--output', default='gps_archives')
        parser.add_argument('--apply', action='store_true')

    def handle(self, *args, **options):
        root = Path(options['output']).resolve()
        try:
            with transaction.atomic():
                batch = ArchiveBatch.objects.get(batch_id=options['batch'], verified=True)
                model = MODELS.get(batch.category)
                if model is None or batch.model_label != model._meta.label or batch.format_version != 2:
                    raise CommandError('Unsupported indexed archive.')
                fields, rows = read_verified(batch, root, model)
                missing = []
                identical = 0
                conflicts = []
                for row in rows:
                    current = model.objects.filter(pk=row['id']).values(*fields).first()
                    if current is not None:
                        if current == row:
                            identical += 1
                        else:
                            conflicts.append(row['id'])
                    elif model is GPSLocation and row['recorded_at'] is not None and model.objects.filter(truck_id=row['truck_id'], recorded_at=row['recorded_at']).exists():
                        conflicts.append(row['id'])
                    else:
                        missing.append(row)
                self.stdout.write(f'MODE: {"RESTORE" if options["apply"] else "DRY RUN"}')
                self.stdout.write(f'Verified records: {len(rows)}\nAlready identical: {identical}\nMissing records: {len(missing)}\nConflicts: {len(conflicts)}')
                if conflicts:
                    raise CommandError(f'Restore refused; conflicting source IDs: {conflicts[:20]}')
                if options['apply']:
                    for row in missing:
                        # Raw model save bypasses auto_now_add, preserving original timestamps.
                        model(**row).save_base(raw=True, force_insert=True)
                        actual = model.objects.filter(pk=row['id']).values(*fields).get()
                        if actual != row:
                            raise CommandError('Restored row differs from archive; rolling back.')
                    if missing:
                        with connection.cursor() as cursor:
                            for sql in connection.ops.sequence_reset_sql(no_style(), [model]):
                                cursor.execute(sql)
            self.stdout.write(self.style.SUCCESS(f'Restored: {len(missing) if options["apply"] else 0}. No records deleted or overwritten.'))
        except ArchiveBatch.DoesNotExist as exc:
            raise CommandError('Verified batch not found.') from exc
        except (OSError, ValueError, TypeError, KeyError, EOFError, csv.Error, IntegrityError) as exc:
            raise CommandError(f'Restore failed: {exc}') from exc
