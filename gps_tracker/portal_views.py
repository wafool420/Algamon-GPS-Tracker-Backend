
import json
import secrets

from datetime import timedelta

from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from django.views.decorators.cache import never_cache

from .models import GPSDevice, PortalCommand
from .auth_views import approved_user, is_manager


PORTAL_DURATION = 300
COMMAND_EXPIRATION = 60


# ============================================================
# SERIALIZE PORTAL COMMAND
# ============================================================

def serialize_command(command):
    now = timezone.now()

    password_expires_at = command.expires_at

    if command.opened_at:
        password_expires_at = (
            command.opened_at
            + timedelta(seconds=command.duration)
        )

    password_available = (
        command.status in (
            "pending",
            "delivered",
            "opened",
        )
        and now < password_expires_at
    )

    return {
        "command_id": command.id,
        "device_id": command.device.device_id,
        "status": command.status,
        "duration": command.duration,
        "portal_password": (
            command.portal_password
            if password_available
            else None
        ),
        "created_at": command.created_at.isoformat(),
        "expires_at": command.expires_at.isoformat(),
        "delivered_at": (
            command.delivered_at.isoformat()
            if command.delivered_at
            else None
        ),
        "opened_at": (
            command.opened_at.isoformat()
            if command.opened_at
            else None
        ),
    }


# ============================================================
# REMOTE PORTAL API
# GET /api/gps/devices/portal/
# POST /api/gps/devices/portal/
# ============================================================

@csrf_exempt
@never_cache
@require_http_methods(["GET", "POST"])
def device_portal(request):

    # ========================================================
    # MANAGER AUTHENTICATION
    # ========================================================

    user = approved_user(request)

    if not user:
        return JsonResponse({
            "success": False,
            "error": "Unauthorized",
        }, status=401)

    if not is_manager(user):
        return JsonResponse({
            "success": False,
            "error": "Manager access required",
        }, status=403)

    # ========================================================
    # READ REQUEST
    # ========================================================

    try:
        if request.method == "POST":
            data = json.loads(request.body)

            if not isinstance(data, dict):
                raise ValueError("Expected JSON object")

            device_id = str(
                data.get("device_id", "")
            ).strip().upper()

        else:
            device_id = request.GET.get(
                "device_id", ""
            ).strip().upper()

        if not device_id or len(device_id) > 80:
            raise ValueError("Valid device_id is required")

    except (ValueError, TypeError):
        return JsonResponse({
            "success": False,
            "error": "Invalid request",
        }, status=400)

    # ========================================================
    # FIND TARGET DEVICE
    # ========================================================

    try:
        with transaction.atomic():

            device = (
                GPSDevice.objects
                .select_for_update()
                .filter(
                    device_id=device_id,
                    truck__isnull=False,
                )
                .first()
            )

            if device is None:
                return JsonResponse({
                    "success": False,
                    "error": "GPS device not found or unlinked",
                }, status=404)

            now = timezone.now()

            commands = PortalCommand.objects.filter(
                device=device
            )

            # Expire commands that were not acknowledged.
            commands.filter(
                status__in=["pending", "delivered"],
                expires_at__lte=now,
            ).update(status="expired")

            # ================================================
            # GET: CHECK PORTAL COMMAND STATUS
            # ================================================

            if request.method == "GET":

                command_id = request.GET.get("command_id")

                if command_id:
                    try:
                        command_id = int(command_id)

                        if not 1 <= command_id <= 4294967295:
                            raise ValueError()

                    except ValueError:
                        return JsonResponse({
                            "success": False,
                            "error": "Invalid command_id",
                        }, status=400)

                    command = commands.filter(
                        pk=command_id
                    ).first()

                    if command is None:
                        return JsonResponse({
                            "success": False,
                            "error": "Command not found",
                        }, status=404)

                else:
                    command = commands.order_by(
                        "-created_at", "-id"
                    ).first()

                return JsonResponse({
                    "success": True,
                    "device_id": device.device_id,
                    "online": device.is_online,
                    "command": (
                        serialize_command(command)
                        if command
                        else None
                    ),
                })

            # ================================================
            # POST: REQUEST REMOTE PORTAL
            # ================================================

            if not device.is_online:
                return JsonResponse({
                    "success": False,
                    "error": "GPS device is offline",
                }, status=409)

            # Prevent repeated requests while a command
            # is waiting for the device.

            existing = commands.filter(
                status__in=["pending", "delivered"],
                expires_at__gt=now,
            ).first()

            if existing:
                return JsonResponse({
                    "success": True,
                    "message": "Portal command already pending",
                    "command": serialize_command(existing),
                })

            # Prevent reopening a recently opened portal.

            recently_opened = commands.filter(
                status="opened",
                opened_at__gt=(
                    now - timedelta(seconds=PORTAL_DURATION)
                ),
            ).exists()

            if recently_opened:
                return JsonResponse({
                    "success": False,
                    "error": "Portal is already open or recently opened",
                }, status=409)

            # ================================================
            # CREATE SECURE TEMPORARY PASSWORD
            # ================================================

            password = secrets.token_hex(12)

            command = PortalCommand.objects.create(
                device=device,
                requested_by=user,
                status="pending",
                portal_password=password,
                duration=PORTAL_DURATION,
                expires_at=(
                    now + timedelta(
                        seconds=COMMAND_EXPIRATION
                    )
                ),
            )

            if command.pk > 4294967295:
                raise IntegrityError(
                    "Firmware command ID limit exceeded"
                )

            return JsonResponse({
                "success": True,
                "message": "Remote portal command created",
                "command": serialize_command(command),
            }, status=201)

    except IntegrityError:
        return JsonResponse({
            "success": False,
            "error": "Unable to create portal command",
        }, status=409)
