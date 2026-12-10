"""Read archived history without restoring it to the active database."""
import csv
import heapq
from itertools import islice
from pathlib import Path

from django.conf import settings
from django.core.management.base import CommandError
from django.db.models import Subquery
from django.db.models.functions import TruncDate

from .models import ArchiveBatch, ArchivedRecord
from .management.commands.restore_gps import read_verified


class ArchiveHistoryError(Exception):
    pass


def missing_index(model, category, truck_id):
    return ArchivedRecord.objects.filter(
        model_label=model._meta.label, truck_id=truck_id,
        batch__category=category, batch__verified=True,
    ).exclude(source_id__in=Subquery(model.objects.order_by().values('pk')))


def archived_days(model, category, truck_id, tz):
    return set(missing_index(model, category, truck_id).annotate(
        day=TruncDate('event_time', tzinfo=tz)
    ).order_by().values_list('day', flat=True).distinct())


def history_page(queryset, category, truck_id, offset, limit, *,
                 start=None, end=None, lower=None, upper=None, reverse=False):
    """Merge missing archive rows with active rows, then paginate globally."""
    model = queryset.model
    index = missing_index(model, category, truck_id)
    if start is not None:
        index = index.filter(event_time__gte=start)
    if end is not None:
        index = index.filter(event_time__lt=end)
    if lower is not None:
        index = index.filter(event_time__gte=lower)
    if upper is not None:
        index = index.filter(event_time__lte=upper)
    ordered = queryset.order_by(*(['-event_time', '-id'] if reverse else ['event_time', 'id']))
    total_active = queryset.count()
    wanted = {}
    for batch_id, source_id in index.values_list('batch_id', 'source_id').iterator():
        wanted.setdefault(batch_id, set()).add(source_id)
    if not wanted:
        return list(ordered[offset:offset + limit]), total_active
    root = Path(getattr(settings, 'GPS_ARCHIVE_ROOT', Path(settings.BASE_DIR) / 'gps_archives')).resolve()
    archived = []
    try:
        for batch_id, ids in wanted.items():
            batch = ArchiveBatch.objects.get(pk=batch_id, verified=True)
            if batch.model_label != model._meta.label or batch.format_version != 2 or batch.category != category:
                raise CommandError('Unsupported archive batch')
            _, rows = read_verified(batch, root, model)
            matched = [row for row in rows if row['id'] in ids]
            if len(matched) != len(ids):
                raise CommandError('Missing indexed records')
            for row in matched:
                obj = model(**row)
                obj.event_time = row.get('recorded_at') or row['timestamp']
                archived.append(obj)
    except (CommandError, ArchiveBatch.DoesNotExist, OSError, ValueError, TypeError, KeyError, EOFError, csv.Error) as exc:
        raise ArchiveHistoryError('Historical archive temporarily unavailable.') from exc
    def key(obj):
        return obj.event_time, obj.pk
    archived.sort(key=key, reverse=reverse)
    merged = heapq.merge(ordered.iterator(chunk_size=2000), archived, key=key, reverse=reverse)
    return list(islice(merged, offset, offset + limit)), total_active + len(archived)
