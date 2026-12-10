
import json
import secrets
import hashlib
import math

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.db.models import Q
from django.db.models.functions import Coalesce, TruncDate
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import (
    require_http_methods,
    require_GET,
    require_POST,
)
from django.shortcuts import render

from .permissions import approved_user_required
from .archive_history import ArchiveHistoryError, archived_days, history_page

from .models import (
    GPSDevice,
    GPSLocation,
    GPSDeviceStatus,
    GPSDeviceLog,
    PortalCommand,
    ArchivedRecord,
)

# ============================================================
# DEVICE AUTHENTICATION
# ============================================================

def authenticated_device(request):
    device_id = request.headers.get(
        "X-Device-ID", ""
    ).strip()

    key = request.headers.get(
        "X-Device-Key", ""
    )

    def auth_error(code, message, status):
        return None, JsonResponse({
            "success": False,
            "error": message,
            "error_code": code,
        }, status=status)

    if not device_id or not key:
        return auth_error(
            "MISSING_DEVICE_CREDENTIALS",
            "Missing device credentials",
            401,
        )

    device = GPSDevice.objects.select_related(
        "truck"
    ).filter(
        device_id=device_id
    ).first()

    if device is None or not device.api_key_hash:
        return auth_error(
            "INVALID_DEVICE_KEY",
            "Invalid device credentials",
            401,
        )

    supplied_hash = hashlib.sha256(
        key.encode("utf-8")
    ).hexdigest()

    if not secrets.compare_digest(
        device.api_key_hash,
        supplied_hash
    ):
        return auth_error(
            "INVALID_DEVICE_KEY",
            "Invalid device credentials",
            401,
        )

    from .pairing_views import confirm_pairing
    confirm_pairing(device)

    if device.truck is None:
        return auth_error(
            "DEVICE_UNLINKED",
            "GPS device is not linked to a truck",
            403,
        )

    return device, None
# ============================================================
# DIAGNOSTICS PAGE
# ============================================================

@approved_user_required
def diagnostics_page(request):
    return render(
        request,
        "gps_tracker/diagnostics.html"
    )


# ============================================================
# RECEIVE GPS LOCATION
# POST /api/gps/
# ============================================================

@csrf_exempt
@require_http_methods(["POST"])
def receive_gps(request):
    try:
        data = json.loads(request.body)

        if not isinstance(data, dict):
            raise ValueError("Expected JSON object")

        device, auth_error = authenticated_device(request)

        if auth_error is not None:
            return auth_error

        truck_id = device.truck.truck_id

        latitude = float(data["latitude"])
        longitude = float(data["longitude"])

        if (
            not math.isfinite(latitude)
            or not -90 <= latitude <= 90
        ):
            raise ValueError("Invalid latitude")

        if (
            not math.isfinite(longitude)
            or not -180 <= longitude <= 180
        ):
            raise ValueError("Invalid longitude")

        satellites = data.get("satellites")
        hdop = data.get("hdop")
        speed = data.get("speed")

        satellites = (
            int(satellites)
            if satellites is not None
            else None
        )

        hdop = (
            float(hdop)
            if hdop is not None
            else None
        )

        speed = (
            float(speed)
            if speed is not None
            else None
        )

        if (
            satellites is not None
            and not 0 <= satellites <= 100
        ):
            raise ValueError("Invalid satellite count")

        if (
            hdop is not None
            and (
                not math.isfinite(hdop)
                or hdop < 0
            )
        ):
            raise ValueError("Invalid HDOP")

        if (
            speed is not None
            and (
                not math.isfinite(speed)
                or speed < 0
            )
        ):
            raise ValueError("Invalid speed")

        # ====================================================
        # ORIGINAL GPS RECORDING TIME
        # ====================================================

        recorded_at = None

        if data.get("recorded_at") is not None:
            recorded_at = parse_datetime(
                str(data["recorded_at"])
            )

            if (
                recorded_at is None
                or timezone.is_naive(recorded_at)
            ):
                raise ValueError(
                    "recorded_at must be ISO 8601 with timezone"
                )

            if recorded_at > timezone.now() + timedelta(minutes=5):
                raise ValueError(
                    "recorded_at cannot be in the future"
                )

        # ====================================================
        # OFFLINE STORAGE RECOVERY FLAG
        # ====================================================

        recovered_from_storage = data.get(
            "recovered_from_storage",
            False,
        )

        if type(recovered_from_storage) is not bool:
            raise ValueError(
                "recovered_from_storage must be true or false"
            )

        # ====================================================
        # GPS LOCATION FIELDS
        # ====================================================

        fields = {
            "latitude": latitude,
            "longitude": longitude,
            "satellites": satellites,
            "hdop": hdop,
            "speed": speed,
            "recovered_from_storage": recovered_from_storage,
        }

        # ====================================================
        # SAVE LOCATION AND PREVENT DUPLICATES
        # ====================================================
        # Check historical archives before inserting GPS data.
        if recorded_at is not None:

            active_exists = GPSLocation.objects.filter(
                truck_id=truck_id,
                recorded_at=recorded_at,
            ).exists()

            if not active_exists:

                archived = ArchivedRecord.objects.filter(
                    model_label=GPSLocation._meta.label,
                    truck_id=truck_id,
                    recorded_at=recorded_at,
                    batch__verified=True,
                ).first()

                if archived is not None:
                    return JsonResponse({
                        "success": True,
                        "message": "GPS location already archived",
                        "id": archived.source_id,
                        "duplicate": True,
                        "archived": True,
                        "recovered_from_storage": recovered_from_storage,
                    }, status=200)

        if recorded_at is not None:
            # A truck can have only one GPS record
            # for each original GPS recording time.
            location, created = GPSLocation.objects.get_or_create(
                truck_id=truck_id,
                recorded_at=recorded_at,
                defaults=fields,
            )

            # A duplicate replay may confirm that the
            # original record was recovered from storage.
            # Never change an existing True flag to False.
            if (
                not created
                and recovered_from_storage
                and not location.recovered_from_storage
            ):
                location.recovered_from_storage = True
                location.save(
                    update_fields=["recovered_from_storage"]
                )

        else:
            # Compatibility with older firmware that
            # does not provide a recorded_at timestamp.
            location = GPSLocation.objects.create(
                truck_id=truck_id,
                **fields
            )
            created = True

        return JsonResponse({
            "success": True,
            "message": (
                "GPS location saved"
                if created
                else "GPS location already saved"
            ),
            "id": location.id,
            "duplicate": not created,
            "recovered_from_storage": (
                location.recovered_from_storage
            ),
        }, status=201 if created else 200)

    except (
        ValueError,
        TypeError,
        KeyError,
        json.JSONDecodeError,
    ) as error:
        return JsonResponse({
            "success": False,
            "error": str(error),
        }, status=400)


# ============================================================
# LATEST GPS LOCATION
# GET /api/gps/latest/
# ============================================================

@approved_user_required
@require_GET
def latest_gps(request):
    linked_trucks = GPSDevice.objects.filter(
        truck__isnull=False
    ).values(
        "truck__truck_id"
    )

    location = (
        GPSLocation.objects
        .filter(truck_id__in=linked_trucks)
        .annotate(
            event_time=Coalesce(
                "recorded_at",
                "timestamp"
            )
        )
        .order_by("-event_time", "-id")
        .first()
    )

    if location is None:
        return JsonResponse({
            "success": False,
            "message": "No GPS data available",
        }, status=404)

    return JsonResponse({
        "success": True,
        "truck_id": location.truck_id,
        "latitude": location.latitude,
        "longitude": location.longitude,
        "satellites": location.satellites,
        "hdop": location.hdop,
        "speed": location.speed,
        "timestamp": (
            location.recorded_at or location.timestamp
        ).isoformat(),
        "recorded_at": (
            location.recorded_at.isoformat()
            if location.recorded_at
            else None
        ),
        "received_at": location.timestamp.isoformat(),
        "recovered_from_storage": (
            location.recovered_from_storage
        ),
    })


# ============================================================
# RECEIVE GPS HEARTBEAT
# POST /api/gps/status/
# ============================================================

@csrf_exempt
@require_http_methods(["POST"])
def receive_gps_status(request):
    try:
        data = json.loads(request.body)

        if not isinstance(data, dict):
            raise ValueError("Expected JSON object")

        device, auth_error = authenticated_device(request)

        if auth_error is not None:
            return auth_error

        truck_id = device.truck.truck_id

        status = str(data["status"]).strip()
        satellites = int(data.get("satellites", 0))

        if status not in (
            "waiting_for_gps_fix",
            "gps_fixed",
        ):
            raise ValueError("Invalid GPS status")

        if not 0 <= satellites <= 100:
            raise ValueError("Invalid satellite count")

        with transaction.atomic():
            current = GPSDevice.objects.select_for_update().get(pk=device.pk)
            if current.truck_id != device.truck_id or current.api_key_hash != device.api_key_hash:
                return JsonResponse({"success": False, "error": "Device authorization changed"}, status=401)

            now = timezone.now()
            heartbeat = GPSDeviceStatus.objects.create(
                truck_id=truck_id,
                status=status,
                satellites=satellites,
            )
            current.last_seen_at = now
            current.save(update_fields=["last_seen_at"])

            commands = PortalCommand.objects.filter(device=current)
            opened_id = data.get("opened_portal_command_id")
            received_id = data.get("last_portal_command_id")
            if type(opened_id) is int and 0 < opened_id <= 4294967295:
                commands.filter(pk=opened_id, delivered_at__isnull=False,
                    status__in=["delivered", "expired"]).update(
                    status="opened", opened_at=now)
            if type(received_id) is int and 0 < received_id <= 4294967295 and received_id != opened_id:
                commands.filter(pk=received_id, status="delivered").update(status="failed")

            active = commands.filter(status__in=["pending", "delivered"])
            active.filter(expires_at__lte=now).update(status="expired")
            response = {"success": True, "message": "GPS heartbeat saved", "id": heartbeat.id}
            if data.get("portal_active") is not True and type(received_id) is int and 0 <= received_id <= 4294967295:
                command = active.filter(expires_at__gt=now, pk__gt=received_id,
                    pk__lte=4294967295).order_by("id").first()
                if command and 12 <= len(command.portal_password) <= 63 and now < command.expires_at <= now + timedelta(seconds=60):
                    command.status = "delivered"
                    if command.delivered_at is None:
                        command.delivered_at = now
                    command.save(update_fields=["status", "delivered_at"])
                    response.update(command="OPEN_PORTAL", command_id=command.pk,
                        target_device_id=current.device_id,
                        expires_at=int(command.expires_at.timestamp()),
                        portal_password=command.portal_password, duration=command.duration)

        return JsonResponse(response, status=201)

    except (
        ValueError,
        TypeError,
        KeyError,
        json.JSONDecodeError,
    ) as error:
        return JsonResponse({
            "success": False,
            "error": str(error),
        }, status=400)


# ============================================================
# LATEST GPS HEARTBEAT
# GET /api/gps/status/latest/
# ============================================================

@approved_user_required
@require_GET
def latest_gps_status(request):
    heartbeat = GPSDeviceStatus.objects.order_by(
        "-timestamp",
        "-id"
    ).first()

    if heartbeat is None:
        return JsonResponse({
            "success": False,
            "message": "No GPS heartbeat available",
        }, status=404)

    return JsonResponse({
        "success": True,
        "truck_id": heartbeat.truck_id,
        "status": heartbeat.status,
        "satellites": heartbeat.satellites,
        "timestamp": heartbeat.timestamp.isoformat(),
    })


# ============================================================
# RECEIVE GPS DIAGNOSTIC LOG
# POST /api/gps/logs/
# ============================================================

@csrf_exempt
@require_POST
def receive_gps_log(request):
    try:
        data = json.loads(request.body)

        if not isinstance(data, dict):
            raise ValueError("Expected JSON object")

        device, auth_error = authenticated_device(request)

        if auth_error is not None:
            return auth_error

        truck_id = device.truck.truck_id

        level = data["level"]
        event = data["event"]
        message = data["message"]

        uptime_ms = data.get("uptime_ms")
        satellites = data.get("satellites")

        if (
            not all(
                isinstance(v, str) and v
                for v in (
                    truck_id,
                    level,
                    event,
                    message,
                )
            )
            or len(truck_id) > 50
            or level not in (
                "INFO",
                "WARNING",
                "ERROR",
            )
            or len(event) > 60
            or len(message) > 255
            or (
                uptime_ms is not None
                and (
                    type(uptime_ms) is not int
                    or uptime_ms < 0
                )
            )
            or (
                satellites is not None
                and (
                    type(satellites) is not int
                    or not 0 <= satellites <= 100
                )
            )
        ):
            raise ValueError("Invalid log fields")

        log = GPSDeviceLog.objects.create(
            truck_id=truck_id,
            level=level,
            event=event,
            message=message,
            uptime_ms=uptime_ms,
            satellites=satellites,
        )

        return JsonResponse({
            "success": True,
            "log_id": log.id,
        }, status=201)

    except (
        ValueError,
        KeyError,
        TypeError,
        UnicodeDecodeError,
        json.JSONDecodeError,
    ):
        return JsonResponse({
            "success": False,
            "error": "Invalid log data",
        }, status=400)


# ============================================================
# LATEST GPS DIAGNOSTIC LOGS
# GET /api/gps/logs/latest/
# ============================================================

@approved_user_required
@require_GET
def latest_gps_logs(request):
    logs = GPSDeviceLog.objects.all()

    truck_id = request.GET.get("truck_id")

    if truck_id:
        logs = logs.filter(truck_id=truck_id)

    results = list(
        logs.values(
            "truck_id",
            "level",
            "event",
            "message",
            "uptime_ms",
            "satellites",
            "timestamp",
        )[:50]
    )

    return JsonResponse({
        "success": True,
        "count": len(results),
        "logs": results,
    })


# ============================================================
# SERIALIZE GPS LOCATION
# ============================================================

def serialize_location(location):
    return {
        "truck_id": location.truck_id,
        "latitude": location.latitude,
        "longitude": location.longitude,
        "speed": location.speed,
        "satellites": location.satellites,
        "hdop": location.hdop,
        "timestamp": (
            location.recorded_at or location.timestamp
        ).isoformat(),
        "recorded_at": (
            location.recorded_at.isoformat()
            if location.recorded_at
            else None
        ),
        "received_at": location.timestamp.isoformat(),
        "recovered_from_storage": (
            location.recovered_from_storage
        ),
    }


# ============================================================
# FLEET LOCATIONS
# GET /api/gps/fleet/
# ============================================================

@approved_user_required
@require_GET
def fleet_locations(request):
    now = timezone.now()
    offline_threshold = timedelta(seconds=90)

    trucks = []

    devices = (
        GPSDevice.objects
        .select_related("truck")
        .filter(truck__isnull=False)
        .order_by("truck__truck_id")
    )

    for device in devices:
        truck = device.truck
        truck_id = truck.truck_id

        # Most recently recorded GPS position
        location = (
            GPSLocation.objects
            .filter(truck_id=truck_id)
            .annotate(
                event_time=Coalesce(
                    "recorded_at",
                    "timestamp"
                )
            )
            .order_by("-event_time", "-id")
            .first()
        )

        # Most recent device heartbeat
        heartbeat = (
            GPSDeviceStatus.objects
            .filter(truck_id=truck_id)
            .order_by("-timestamp", "-id")
            .first()
        )

        is_online = False
        last_seen_seconds = None
        last_heartbeat = None
        gps_status = "unknown"

        if heartbeat is not None:
            last_heartbeat = heartbeat.timestamp.isoformat()
            gps_status = heartbeat.status

            last_seen_seconds = max(
                0,
                round(
                    (now - heartbeat.timestamp).total_seconds()
                ),
            )

            is_online = (
                now - heartbeat.timestamp
            ) <= offline_threshold

        truck_data = {
            "truck_id": truck_id,
            "name": truck.name,
            "plate_number": truck.plate_number,
            "device_id": device.device_id,
            "gps_linked": True,
            "online": is_online,
            "connection_status": (
                "online" if is_online else "offline"
            ),
            "last_seen_seconds": last_seen_seconds,
            "last_heartbeat": last_heartbeat,
            "gps_status": gps_status,
            "has_location": location is not None,
            "latitude": None,
            "longitude": None,
            "speed": None,
            "satellites": None,
            "hdop": None,
            "timestamp": None,
        }

        if location is not None:
            truck_data.update(
                serialize_location(location)
            )

        trucks.append(truck_data)

    return JsonResponse({
        "success": True,
        "count": len(trucks),
        "trucks": trucks,
    })


# Timeline dates use Philippine local time, independent of server timezone.
TIMELINE_TZ = ZoneInfo("Asia/Manila")
POWER_EVENTS = ("USB_POWER_ON", "USB_POWER_OFF", "BATTERY_POWER_ON", "BATTERY_POWER_OFF")


def timeline_day_bounds(value):
    day = date.fromisoformat(value)
    if day.isoformat() != value:
        raise ValueError("date must be YYYY-MM-DD")
    return (datetime.combine(day, time.min, tzinfo=TIMELINE_TZ),
            datetime.combine(day + timedelta(days=1), time.min, tzinfo=TIMELINE_TZ))


@approved_user_required
@require_GET
def timeline_dates(request):
    truck_id = request.GET.get("truck_id", "").strip()
    if not truck_id or len(truck_id) > 50:
        return JsonResponse({"success": False, "error": "Valid truck_id required"}, status=400)
    if not GPSDevice.objects.filter(truck__truck_id=truck_id).exists():
        return JsonResponse({"success": False, "error": "Truck has no linked GPS device"}, status=404)
    gps_days = GPSLocation.objects.filter(truck_id=truck_id).annotate(
        day=TruncDate(Coalesce("recorded_at", "timestamp"), tzinfo=TIMELINE_TZ)
    ).order_by().values_list("day", flat=True).distinct()
    power_days = GPSDeviceLog.objects.filter(truck_id=truck_id, event__in=POWER_EVENTS).annotate(
        day=TruncDate("timestamp", tzinfo=TIMELINE_TZ)
    ).order_by().values_list("day", flat=True).distinct()
    days = sorted(({d for d in gps_days if d is not None} | {d for d in power_days if d is not None} | archived_days(GPSLocation, "gps_locations", truck_id, TIMELINE_TZ) | archived_days(GPSDeviceLog, "power_events", truck_id, TIMELINE_TZ)) - {None}, reverse=True)
    return JsonResponse({"success": True, "truck_id": truck_id, "dates": [d.isoformat() for d in days]})


# ============================================================
# TRUCK GPS HISTORY
# GET /api/gps/history/
# ============================================================

@approved_user_required
@require_GET
def truck_history(request):
    truck_id = request.GET.get(
        "truck_id", ""
    ).strip()

    if not truck_id or len(truck_id) > 50:
        return JsonResponse({
            "success": False,
            "error": "Valid truck_id is required",
        }, status=400)

    if not GPSDevice.objects.filter(
        truck__truck_id=truck_id
    ).exists():
        return JsonResponse({
            "success": False,
            "error": "Truck has no linked GPS device",
        }, status=404)

    try:
        limit = int(
            request.GET.get("limit", "500")
        )
        offset = int(
            request.GET.get("offset", "0")
        )

    except ValueError:
        return JsonResponse({
            "success": False,
            "error": "Invalid pagination parameters",
        }, status=400)

    if not 1 <= limit <= 1000 or offset < 0:
        return JsonResponse({
            "success": False,
            "error": (
                "limit must be 1-1000 "
                "and offset must be >= 0"
            ),
        }, status=400)

    queryset = (
        GPSLocation.objects
        .filter(truck_id=truck_id)
        .annotate(
            event_time=Coalesce(
                "recorded_at",
                "timestamp"
            )
        )
    )

    start = end = lower = upper = None
    if "date" in request.GET:
        try:
            start, end = timeline_day_bounds(request.GET["date"])
        except (ValueError, OverflowError):
            return JsonResponse({"success": False, "error": "date must be YYYY-MM-DD"}, status=400)
        queryset = queryset.filter(
            Q(recorded_at__gte=start, recorded_at__lt=end) |
            Q(recorded_at__isnull=True, timestamp__gte=start, timestamp__lt=end)
        )

    for parameter, lookup in (
        ("start", "event_time__gte"),
        ("end", "event_time__lte"),
    ):
        value = request.GET.get(parameter)

        if value:
            parsed = parse_datetime(value)

            if (
                parsed is None
                or timezone.is_naive(parsed)
            ):
                return JsonResponse({
                    "success": False,
                    "error": (
                        f"{parameter} must be an "
                        "ISO 8601 datetime with timezone"
                    ),
                }, status=400)

            if parameter == "start":
                lower = parsed
            else:
                upper = parsed
            queryset = queryset.filter(
                **{lookup: parsed}
            )

    try:
        records, total = history_page(queryset, "gps_locations", truck_id, offset, limit,
                                      start=start, end=end, lower=lower, upper=upper)
    except ArchiveHistoryError:
        return JsonResponse({"success": False, "error": "Historical archive temporarily unavailable."}, status=503)

    return JsonResponse({
        "success": True,
        "truck_id": truck_id,
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": (
            offset + len(records) < total
        ),
        "locations": [
            serialize_location(record)
            for record in records
        ],
    })


# USB and backup battery power event history
@approved_user_required
@require_GET
def power_events(request):
    truck_id = request.GET.get("truck_id", "").strip()
    if not truck_id or len(truck_id) > 50:
        return JsonResponse({"success": False, "error": "Valid truck_id required"}, status=400)
    try:
        limit = int(request.GET.get("limit", "100"))
        offset = int(request.GET.get("offset", "0"))
        if not 1 <= limit <= 1000 or offset < 0:
            raise ValueError()
    except ValueError:
        return JsonResponse({"success": False, "error": "Invalid pagination"}, status=400)
    if not GPSDevice.objects.filter(truck__truck_id=truck_id).exists():
        return JsonResponse({"success": False, "error": "Truck has no linked GPS device"}, status=404)
    logs = GPSDeviceLog.objects.filter(truck_id=truck_id, event__in=POWER_EVENTS).annotate(event_time=Coalesce("timestamp", "timestamp"))
    start = end = None
    if "date" in request.GET:
        try:
            start, end = timeline_day_bounds(request.GET["date"])
        except (ValueError, OverflowError):
            return JsonResponse({"success": False, "error": "date must be YYYY-MM-DD"}, status=400)
        logs = logs.filter(timestamp__gte=start, timestamp__lt=end)
    try:
        rows, total = history_page(logs, "power_events", truck_id, offset, limit, start=start, end=end, reverse=True)
    except ArchiveHistoryError:
        return JsonResponse({"success": False, "error": "Historical archive temporarily unavailable."}, status=503)
    return JsonResponse({"success": True, "truck_id": truck_id,
        "has_more": offset + len(rows) < total, "events": [
            {"id": row.pk, "event": row.event, "message": row.message,
             "received_at": row.timestamp.isoformat(), "uptime_ms": row.uptime_ms,
             "initial_state": "(initial state)" in row.message}
            for row in rows[:limit]]})
