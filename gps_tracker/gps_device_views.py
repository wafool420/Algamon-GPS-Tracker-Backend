"""GPS device enrollment and truck linking, manager-only mutations."""
import hashlib
import json
import secrets
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from .auth_views import approved_user, is_manager
from .models import GPSDevice, Truck

def manager(request):
    user = approved_user(request)
    if not user:
        return JsonResponse({"success": False, "error": "Unauthorized"}, status=401)
    if not is_manager(user):
        return JsonResponse({"success": False, "error": "Manager access required"}, status=403)
    return None

@csrf_exempt
@require_http_methods(["GET", "POST"])
def devices(request):
    denied = manager(request)
    if denied is not None:
        return denied
    if request.method == "GET":
        return JsonResponse({"success": True, "devices": [
            {"device_id": d.device_id, "truck_id": d.truck.truck_id if d.truck else None}
            for d in GPSDevice.objects.select_related("truck").order_by("device_id")
        ]})
    try:
        data = json.loads(request.body)
        device_id = str(data["device_id"]).strip()
        if not 1 <= len(device_id) <= 80:
            raise ValueError("Device ID must be 1–80 characters")
        secret = secrets.token_urlsafe(32)
        GPSDevice.objects.create(device_id=device_id, api_key_hash=hashlib.sha256(secret.encode()).hexdigest())
        return JsonResponse({"success": True, "device_id": device_id, "device_key": secret,
                             "message": "Save device_key now; it cannot be retrieved again"}, status=201)
    except IntegrityError:
        return JsonResponse({"success": False, "error": "Device ID already exists"}, status=409)
    except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)

@csrf_exempt
@require_http_methods(["POST"])
def link_device(request):
    denied = manager(request)
    if denied is not None:
        return denied
    try:
        data = json.loads(request.body)
        device_id = str(data["device_id"]).strip()
        truck_id = str(data["truck_id"]).strip()
        with transaction.atomic():
            device = GPSDevice.objects.select_for_update().get(device_id=device_id)
            truck = Truck.objects.select_for_update().get(truck_id=truck_id)
            if device.truck_id is not None and device.truck_id != truck.pk:
                return JsonResponse({"success": False, "error": "Device is linked to another truck"}, status=409)
            if GPSDevice.objects.filter(truck=truck).exclude(pk=device.pk).exists():
                return JsonResponse({"success": False, "error": "Truck already has a GPS device"}, status=409)
            device.truck = truck
            device.save(update_fields=["truck"])
        return JsonResponse({"success": True, "device_id": device_id, "truck_id": truck_id})
    except (GPSDevice.DoesNotExist, Truck.DoesNotExist):
        return JsonResponse({"success": False, "error": "Truck or GPS device not found"}, status=404)
    except IntegrityError:
        return JsonResponse({"success": False, "error": "Truck already linked"}, status=409)
    except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)

@csrf_exempt
@require_http_methods(["POST"])
def unlink_device(request):
    denied = manager(request)
    if denied is not None:
        return denied
    try:
        data = json.loads(request.body)
        device = GPSDevice.objects.get(device_id=str(data["device_id"]).strip())
        device.truck = None
        device.save(update_fields=["truck"])
        return JsonResponse({"success": True, "device_id": device.device_id})
    except GPSDevice.DoesNotExist:
        return JsonResponse({"success": False, "error": "GPS device not found"}, status=404)
    except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        return JsonResponse({"success": False, "error": str(exc)}, status=400)
