import base64
import csv
import gzip
import hashlib
import json
import os

from pathlib import Path
from uuid import UUID, uuid4
from django.core.management.base import CommandError


from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction, IntegrityError
from django.db.models import OuterRef, Subquery, Q, Exists
from django.db.models.functions import Coalesce
from django.utils import timezone

from gps_tracker.models import (
    GPSLocation,
    GPSDeviceStatus,
    GPSDeviceLog,
    ArchiveBatch,
    ArchivedRecord,
)


GPS_RETENTION_DAYS = 90
HEARTBEAT_RETENTION_DAYS = 7
DIAGNOSTIC_RETENTION_DAYS = 30
IMPORTANT_LOG_RETENTION_DAYS = 90

POWER_EVENTS = [
    "USB_POWER_ON",
    "USB_POWER_OFF",
    "BATTERY_POWER_ON",
    "BATTERY_POWER_OFF",
]



# Version 2: JSON cells with explicit tags for non-JSON scalar types.
# Every cell is a tagged pair, so JSONField dictionaries cannot collide
# with reserved type tags.
def encode_cell(value):
    if isinstance(value, datetime):
        tag, payload = "datetime", value.isoformat()
    elif isinstance(value, date):
        tag, payload = "date", value.isoformat()
    elif isinstance(value, time):
        tag, payload = "time", value.isoformat()
    elif isinstance(value, Decimal):
        tag, payload = "decimal", str(value)
    elif isinstance(value, UUID):
        tag, payload = "uuid", str(value)
    elif isinstance(value, (bytes, bytearray, memoryview)):
        tag, payload = "bytes", base64.b64encode(value).decode("ascii")
    elif isinstance(value, timedelta):
        tag, payload = "duration", [value.days, value.seconds, value.microseconds]
    else:
        tag, payload = "json", value
    return json.dumps([tag, payload], ensure_ascii=False, allow_nan=False,
                      sort_keys=True, separators=(",", ":"))


def decode_cell(cell):
    tag, payload = json.loads(cell)
    if tag == "json":
        return payload
    if tag == "datetime":
        return datetime.fromisoformat(payload)
    if tag == "date":
        return date.fromisoformat(payload)
    if tag == "time":
        return time.fromisoformat(payload)
    if tag == "decimal":
        return Decimal(payload)
    if tag == "uuid":
        return UUID(payload)
    if tag == "bytes":
        return base64.b64decode(payload, validate=True)
    if tag == "duration":
        return timedelta(days=payload[0], seconds=payload[1], microseconds=payload[2])
    raise CommandError(f"Unsupported archive cell type: {tag}")


def write_archive(queryset, category, root):
    directory = root / category
    directory.mkdir(parents=True, exist_ok=True)

    fields = [
        field.attname
        for field in queryset.model._meta.concrete_fields
    ]

    batch_id = uuid4().hex
    stamp = timezone.now().strftime("%Y%m%dT%H%M%SZ")

    filename = f"{category}_{stamp}_{batch_id}.csv.gz"

    destination = directory / filename
    temporary = directory / f"{filename}.tmp"

    manifest = directory / f"{filename}.json"
    manifest_temp = directory / f"{filename}.json.tmp"

    count = 0
    expected_hash = hashlib.sha256()

    def normalize(row):
        return [encode_cell(value) for value in row]

    def hash_row(hasher, row):
        hasher.update(
            json.dumps(row, ensure_ascii=False).encode("utf-8")
            + b"\n"
        )

    try:
        with gzip.open(
            temporary,
            "wt",
            encoding="utf-8",
            newline="",
        ) as file:
            writer = csv.writer(file)
            writer.writerow(fields)

            rows = queryset.order_by("pk").values_list(*fields)

            for row in rows.iterator(chunk_size=2000):
                values = normalize(row)
                writer.writerow(values)
                hash_row(expected_hash, values)
                count += 1

        if count == 0:
            temporary.unlink()
            return None

        # Verify that the compressed file is readable
        # and contains exactly the exported records.

        verified_count = 0
        verified_hash = hashlib.sha256()

        with gzip.open(
            temporary,
            "rt",
            encoding="utf-8",
            newline="",
        ) as file:
            reader = csv.reader(file)

            if next(reader, None) != fields:
                raise CommandError("Archive header mismatch.")

            for row in reader:
                if len(row) != len(fields):
                    raise CommandError("Invalid archive row.")

                if [encode_cell(decode_cell(cell)) for cell in row] != row:
                    raise CommandError("Archive cell round-trip verification failed.")

                hash_row(verified_hash, row)
                verified_count += 1

        if verified_count != count:
            raise CommandError("Archive record count mismatch.")

        if verified_hash.hexdigest() != expected_hash.hexdigest():
            raise CommandError("Archive content verification failed.")

        checksum = hashlib.sha256()

        with temporary.open("rb") as file:
            for chunk in iter(lambda: file.read(1024 * 1024), b""):
                checksum.update(chunk)

        metadata = {
            "batch_id": batch_id,
            "format_version": 2,
            "cell_encoding": "tagged-json-v1",
            "field_schema": [
                {"name": field.attname, "type": field.get_internal_type(),
                 "null": field.null, "primary_key": field.primary_key}
                for field in queryset.model._meta.concrete_fields
            ],
            "category": category,
            "model": queryset.model._meta.label,
            "filename": filename,
            "created_at": timezone.now().isoformat(),
            "records": count,
            "fields": fields,
            "sha256": checksum.hexdigest(),
            "content_sha256": verified_hash.hexdigest(),
            "compressed_bytes": temporary.stat().st_size,
            "verified": True,
        }

        with manifest_temp.open("w", encoding="utf-8") as file:
            json.dump(metadata, file, indent=2)

        os.replace(temporary, destination)
        os.replace(manifest_temp, manifest)

        return metadata

    finally:
        temporary.unlink(missing_ok=True)
        manifest_temp.unlink(missing_ok=True)


def unindexed(queryset):
    existing = ArchivedRecord.objects.filter(
        model_label=queryset.model._meta.label,
        source_id=OuterRef("pk"),
    )
    return queryset.filter(~Exists(existing))


def register_archive(metadata, root):
    # Build the index from the exported file, never a fresh source query.
    relative = Path(metadata["category"]) / metadata["filename"]
    path = root / relative
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != metadata["sha256"]:
        raise CommandError("Archive checksum changed before registration.")

    try:
        with transaction.atomic():
            batch = ArchiveBatch.objects.create(
                batch_id=metadata["batch_id"],
                category=metadata["category"],
                model_label=metadata["model"],
                file_path=relative.as_posix(),
                record_count=metadata["records"],
                sha256=metadata["sha256"],
                content_sha256=metadata["content_sha256"],
                format_version=metadata["format_version"],
                compressed_bytes=metadata["compressed_bytes"],
                created_at=datetime.fromisoformat(metadata["created_at"]),
                verified=True,
            )
            pending = []
            count = 0
            content_hash = hashlib.sha256()
            with gzip.open(path, "rt", encoding="utf-8", newline="") as stream:
                reader = csv.reader(stream)
                fields = next(reader, None)
                if fields != metadata["fields"]:
                    raise CommandError("Archive header mismatch during registration.")
                for cells in reader:
                    if len(cells) != len(fields):
                        raise CommandError("Invalid archive row during registration.")
                    content_hash.update(json.dumps(cells, ensure_ascii=False).encode("utf-8") + b"\n")
                    row = dict(zip(fields, map(decode_cell, cells)))
                    recorded_at = row.get("recorded_at")
                    pending.append(ArchivedRecord(
                        batch=batch,
                        model_label=metadata["model"],
                        source_id=row["id"],
                        truck_id=row["truck_id"],
                        recorded_at=recorded_at,
                        event_time=recorded_at if recorded_at is not None else row["timestamp"],
                    ))
                    count += 1
                    if len(pending) >= 1000:
                        ArchivedRecord.objects.bulk_create(pending, batch_size=1000)
                        pending.clear()
                if pending:
                    ArchivedRecord.objects.bulk_create(pending, batch_size=1000)
            if count != metadata["records"] or content_hash.hexdigest() != metadata["content_sha256"]:
                raise CommandError("Archive content mismatch during registration.")
    except IntegrityError as exc:
        raise CommandError(
            f"Archive registration conflict for {relative}. "
            "Index transaction rolled back; archive files retained. "
            "No source records deleted."
        ) from exc
    return batch


class Command(BaseCommand):
    help = "Scan GPS records for archive and retention eligibility."

    def add_arguments(self, parser):
        parser.add_argument(
            "--archive",
            action="store_true",
            help="Create verified archives without deleting records.",
        )

        parser.add_argument(
            "--output",
            default="gps_archives",
            help="Archive output directory.",
        )

    def handle(self, *args, **options):
        now = timezone.now()

        gps_cutoff = now - timedelta(
            days=GPS_RETENTION_DAYS
        )

        heartbeat_cutoff = now - timedelta(
            days=HEARTBEAT_RETENTION_DAYS
        )

        diagnostic_cutoff = now - timedelta(
            days=DIAGNOSTIC_RETENTION_DAYS
        )

        important_cutoff = now - timedelta(
            days=IMPORTANT_LOG_RETENTION_DAYS
        )

        # Preserve the latest GPS location of every truck.
        latest_gps = (
            GPSLocation.objects.filter(
                truck_id=OuterRef("truck_id")
            )
            .annotate(
                event_time=Coalesce(
                    "recorded_at", "timestamp"
                )
            )
            .order_by("-event_time", "-id")
            .values("id")[:1]
        )

        gps_candidates = (
            GPSLocation.objects.annotate(
                event_time=Coalesce(
                    "recorded_at", "timestamp"
                )
            )
            .filter(
                event_time__lt=gps_cutoff,
                timestamp__lt=gps_cutoff,
            )
            .exclude(pk=Subquery(latest_gps))
        )

        # Preserve the latest heartbeat of every truck.
        latest_heartbeat = (
            GPSDeviceStatus.objects.filter(
                truck_id=OuterRef("truck_id")
            )
            .order_by("-timestamp", "-id")
            .values("id")[:1]
        )

        heartbeat_candidates = (
            GPSDeviceStatus.objects.filter(
                timestamp__lt=heartbeat_cutoff
            )
            .exclude(pk=Subquery(latest_heartbeat))
        )

        important_logs = (
            Q(event__in=POWER_EVENTS)
            | Q(level__in=["ERROR", "WARNING"])
        )

        routine_candidates = (
            GPSDeviceLog.objects.filter(
                timestamp__lt=diagnostic_cutoff
            )
            .exclude(important_logs)
        )

        power_candidates = GPSDeviceLog.objects.filter(
            event__in=POWER_EVENTS,
            timestamp__lt=important_cutoff,
        )

        error_candidates = (
            GPSDeviceLog.objects.filter(
                level__in=["ERROR", "WARNING"],
                timestamp__lt=important_cutoff,
            )
            .exclude(event__in=POWER_EVENTS)
        )

        gps_count = gps_candidates.count()
        heartbeat_count = heartbeat_candidates.count()
        routine_count = routine_candidates.count()
        power_count = power_candidates.count()
        error_count = error_candidates.count()

        archive_count = (
            gps_count + power_count + error_count
        )

        cleanup_count = (
            heartbeat_count + routine_count
        )

        self.stdout.write(
            "\n========================================"
        )
        self.stdout.write(
            " ALGAMON GPS RETENTION SCANNER"
        )
        self.stdout.write(
            "========================================"
        )

        self.stdout.write(
            "\nMODE: ARCHIVE (INDEX WRITES ONLY)" if options["archive"] else "\nMODE: DRY RUN (READ ONLY)"
        )

        self.stdout.write("\nCURRENT DATABASE")

        self.stdout.write(
            f"GPS locations: {GPSLocation.objects.count():,}"
        )

        self.stdout.write(
            f"Heartbeats: {GPSDeviceStatus.objects.count():,}"
        )

        self.stdout.write(
            f"Diagnostic logs: {GPSDeviceLog.objects.count():,}"
        )

        self.stdout.write("\nARCHIVE CANDIDATES")

        self.stdout.write(
            f"GPS locations: {gps_count:,}"
        )

        self.stdout.write(
            f"Power events: {power_count:,}"
        )

        self.stdout.write(
            f"Errors and warnings: {error_count:,}"
        )

        self.stdout.write("\nCLEANUP CANDIDATES")

        self.stdout.write(
            f"Old heartbeats: {heartbeat_count:,}"
        )

        self.stdout.write(
            f"Routine diagnostics: {routine_count:,}"
        )

        self.stdout.write("\nSUMMARY")

        self.stdout.write(
            f"Records eligible for archive: {archive_count:,}"
        )

        self.stdout.write(
            f"Records eligible for cleanup: {cleanup_count:,}"
        )

        self.stdout.write(
            self.style.SUCCESS(
                "\nScan complete. No records modified or deleted."
            )
        )


        if options["archive"]:
            root = Path(options["output"]).resolve()

            self.stdout.write("\nCREATING ARCHIVES")
            self.stdout.write(f"Directory: {root}")

            datasets = [
                ("gps_locations", gps_candidates),
                ("power_events", power_candidates),
                ("error_logs", error_candidates),
            ]

            # Relative file paths are interpreted under one fixed archive root.
            # Fail closed if an existing indexed archive is missing here.
            for batch in ArchiveBatch.objects.all().iterator(chunk_size=1000):
                path = root / batch.file_path
                if not batch.verified or not path.is_file() or not Path(str(path) + ".json").is_file():
                    raise CommandError(f"Missing or unverified indexed archive: {path}. Check archive root before continuing.")

            total_archived = 0

            for category, queryset in datasets:
                eligible = queryset.count()
                queryset = unindexed(queryset)
                self.stdout.write(f"{category}: {eligible - queryset.count():,} already indexed.")
                result = write_archive(
                    queryset,
                    category,
                    root,
                )

                if result is None:
                    self.stdout.write(
                        f"{category}: No new eligible records."
                    )
                    continue

                register_archive(result, root)
                total_archived += result["records"]

                self.stdout.write(
                    self.style.SUCCESS(
                        f"{category}: "
                        f"{result['records']} records archived "
                        f"verified and indexed."
                    )
                )

                self.stdout.write(
                    f"File: {result['filename']}"
                )

                self.stdout.write(
                    f"SHA-256: {result['sha256']}"
                )

            self.stdout.write(
                self.style.SUCCESS(
                    f"\nTotal archived: {total_archived:,}"
                )
            )

            self.stdout.write(
                "No source database records deleted."
            )

