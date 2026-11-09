
"""
ALGAMON GPS TRACKER
Device Registration, Authentication Key Management,
and Truck Assignment API.

Manager-only endpoints.
"""

import hashlib
import json
import secrets
import re

from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from .auth_views import approved_user, is_manager
from .models import GPSDevice, Truck


# ============================================================
# MANAGER AUTHENTICATION
# ============================================================

def manager(request):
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

    return None


# ============================================================
# JSON REQUEST PARSER
# ============================================================

def parse_json(request):
    data = json.loads(request.body)

    if not isinstance(data, dict):
        raise ValueError("Expected JSON object")

    return data


# ============================================================
# DEVICE ID VALIDATION
# ============================================================

def validate_device_id(value):
    device_id = str(value).strip()

    if not re.fullmatch(
        r"ALG-GPS-[0-9A-Fa-f]{12}",
        device_id
    ):
        raise ValueError(
            "Invalid Device ID. Expected "
            "ALG-GPS-XXXXXXXXXXXX"
        )

    return device_id.upper()


# ============================================================
# GENERATE SECURE DEVICE KEY
# ============================================================

def generate_device_key():
    secret = secrets.token_urlsafe(32)

    secret_hash = hashlib.sha256(
        secret.encode("utf-8")
    ).hexdigest()

    return secret, secret_hash


# ============================================================
# LIST AND REGISTER GPS DEVICES
#
# GET  /api/gps/devices/
# POST /api/gps/devices/
# ============================================================

@csrf_exempt
@require_http_methods(["GET", "POST"])
def devices(request):

    denied = manager(request)

    if denied is not None:
        return denied

    # --------------------------------------------------------
    # GET - LIST ALL REGISTERED DEVICES
    # --------------------------------------------------------

    if request.method == "GET":

        registered_devices = GPSDevice.objects.select_related(
            "truck"
        ).order_by(
            "device_id"
        )

        results = []

        for device in registered_devices:

            results.append({
                "device_id": device.device_id,
                "truck_id": (
                    device.truck.truck_id
                    if device.truck
                    else None
                ),
                "truck_name": (
                    device.truck.name
                    if device.truck
                    else None
                ),
                "plate_number": (
                    device.truck.plate_number
                    if device.truck
                    else None
                ),
                "linked": device.truck is not None,
            })

        return JsonResponse({
            "success": True,
            "count": len(results),
            "devices": results,
        })

    # --------------------------------------------------------
    # POST - REGISTER NEW GPS DEVICE
    # --------------------------------------------------------

    try:
        data = parse_json(request)

        device_id = validate_device_id(
            data["device_id"]
        )

        secret, secret_hash = generate_device_key()

        GPSDevice.objects.create(
            device_id=device_id,
            api_key_hash=secret_hash,
        )

        return JsonResponse({
            "success": True,
            "device_id": device_id,
            "device_key": secret,
            "message": (
                "Device registered successfully. "
                "Copy the Device Key now. "
                "It cannot be retrieved again."
            ),
        }, status=201)

    except IntegrityError:
        return JsonResponse({
            "success": False,
            "error": "Device ID already exists",
        }, status=409)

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
# LINK DEVICE TO TRUCK
#
# POST /api/gps/devices/link/
# ============================================================

@csrf_exempt
@require_http_methods(["POST"])
def link_device(request):

    denied = manager(request)

    if denied is not None:
        return denied

    try:
        data = parse_json(request)

        device_id = validate_device_id(
            data["device_id"]
        )

        truck_id = str(
            data["truck_id"]
        ).strip()

        if not truck_id or len(truck_id) > 50:
            raise ValueError("Invalid Truck ID")

        with transaction.atomic():

            device = GPSDevice.objects.select_for_update().get(
                device_id=device_id
            )

            truck = Truck.objects.select_for_update().get(
                truck_id=truck_id
            )

            if (
                device.truck_id is not None
                and device.truck_id != truck.pk
            ):
                return JsonResponse({
                    "success": False,
                    "error": (
                        "Device is already linked "
                        "to another truck"
                    ),
                }, status=409)

            existing_device = GPSDevice.objects.filter(
                truck=truck
            ).exclude(
                pk=device.pk
            ).exists()

            if existing_device:
                return JsonResponse({
                    "success": False,
                    "error": (
                        "Truck already has "
                        "a GPS device"
                    ),
                }, status=409)

            device.truck = truck

            device.save(
                update_fields=["truck"]
            )

        return JsonResponse({
            "success": True,
            "device_id": device_id,
            "truck_id": truck_id,
            "message": "Device linked successfully",
        })

    except (
        GPSDevice.DoesNotExist,
        Truck.DoesNotExist,
    ):
        return JsonResponse({
            "success": False,
            "error": "Truck or GPS device not found",
        }, status=404)

    except IntegrityError:
        return JsonResponse({
            "success": False,
            "error": "Truck already linked",
        }, status=409)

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
# UNLINK DEVICE FROM TRUCK
#
# POST /api/gps/devices/unlink/
# ============================================================

@csrf_exempt
@require_http_methods(["POST"])
def unlink_device(request):

    denied = manager(request)

    if denied is not None:
        return denied

    try:
        data = parse_json(request)

        device_id = validate_device_id(
            data["device_id"]
        )

        with transaction.atomic():

            device = GPSDevice.objects.select_for_update().get(
                device_id=device_id
            )

            device.truck = None

            device.save(
                update_fields=["truck"]
            )

        return JsonResponse({
            "success": True,
            "device_id": device_id,
            "message": "Device unlinked successfully",
        })

    except GPSDevice.DoesNotExist:
        return JsonResponse({
            "success": False,
            "error": "GPS device not found",
        }, status=404)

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
# REGENERATE DEVICE KEY
#
# POST /api/gps/devices/regenerate-key/
# ============================================================

@csrf_exempt
@require_http_methods(["POST"])
def regenerate_device_key(request):

    denied = manager(request)

    if denied is not None:
        return denied

    try:
        data = parse_json(request)

        device_id = validate_device_id(
            data["device_id"]
        )

        secret, secret_hash = generate_device_key()

        with transaction.atomic():

            device = GPSDevice.objects.select_for_update().get(
                device_id=device_id
            )

            device.api_key_hash = secret_hash

            device.save(
                update_fields=["api_key_hash"]
            )

        return JsonResponse({
            "success": True,
            "device_id": device_id,
            "device_key": secret,
            "message": (
                "Device Key regenerated successfully. "
                "The previous key is now invalid. "
                "Copy this new key and configure "
                "the ESP32 again."
            ),
        })

    except GPSDevice.DoesNotExist:
        return JsonResponse({
            "success": False,
            "error": "GPS device not found",
        }, status=404)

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
