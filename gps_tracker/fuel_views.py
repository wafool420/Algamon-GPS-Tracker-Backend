import json
from decimal import Decimal, InvalidOperation
from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from django.contrib.auth import get_user_model
from .auth_views import approved_user, is_manager
from .models import Truck, FuelEntry


def money(value, name, allow_zero=False):
    try:
        n = Decimal(str(value))
        if not n.is_finite() or (n < 0 if allow_zero else n <= 0):
            raise ValueError()
        return n
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(f"Invalid {name}")


def truck_json(truck):
    fuel = truck.estimated_fuel_liters
    efficiency = truck.fuel_efficiency_km_per_liter
    return {"truck_id": truck.truck_id, "name": truck.name, "plate_number": truck.plate_number,
            "tank_capacity_liters": str(truck.tank_capacity_liters),
            "fuel_efficiency_km_per_liter": str(efficiency),
            "estimated_fuel_liters": str(fuel) if fuel is not None else None,
            "estimated_range_km": str((fuel * efficiency).quantize(Decimal("0.01"))) if fuel is not None else None,
            "assigned_driver_id": truck.assigned_driver_id}


@csrf_exempt
@require_http_methods(["GET", "POST"])
def trucks(request):
    user = approved_user(request)
    if not user:
        return JsonResponse({"success": False, "error": "Unauthorized"}, status=401)
    if request.method == "GET":
        qs = Truck.objects.all().order_by("truck_id") if is_manager(user) else Truck.objects.filter(assigned_driver=user).order_by("truck_id")
        return JsonResponse({"success": True, "trucks": [truck_json(t) for t in qs]})
    if not is_manager(user):
        return JsonResponse({"success": False, "error": "Manager access required"}, status=403)
    try:
        data = json.loads(request.body)
        truck_id = str(data["truck_id"]).strip()
        if not truck_id or len(truck_id) > 50:
            raise ValueError("Invalid truck ID")
        capacity = money(data["tank_capacity_liters"], "tank capacity")
        efficiency = money(data["fuel_efficiency_km_per_liter"], "fuel efficiency")
        fuel = data.get("estimated_fuel_liters")
        fuel = money(fuel, "initial fuel", True) if fuel is not None else None
        if fuel is not None and fuel > capacity:
            raise ValueError("Initial fuel exceeds tank capacity")
        driver_id = data.get("assigned_driver_id")
        driver = None
        if driver_id is not None:
            driver = get_user_model().objects.filter(pk=driver_id, is_active=True, profile__approval_status="approved").first()
            if driver is None:
                raise ValueError("Assigned driver not found or approved")
        truck = Truck.objects.create(truck_id=truck_id, name=str(data.get("name", ""))[:100],
            plate_number=str(data.get("plate_number", ""))[:30], tank_capacity_liters=capacity,
            fuel_efficiency_km_per_liter=efficiency, estimated_fuel_liters=fuel, assigned_driver=driver)
        return JsonResponse({"success": True, "truck": truck_json(truck)}, status=201)
    except Exception as e:
        if e.__class__.__name__ == "IntegrityError":
            return JsonResponse({"success": False, "error": "Truck ID already exists"}, status=409)
        if isinstance(e, (ValueError, KeyError, TypeError, json.JSONDecodeError)):
            return JsonResponse({"success": False, "error": str(e)}, status=400)
        raise


@csrf_exempt
@require_http_methods(["GET", "POST"])
def fuel_entries(request):
    user = approved_user(request)
    if not user:
        return JsonResponse({"success": False, "error": "Unauthorized"}, status=401)
    if request.method == "GET":
        truck_id = request.GET.get("truck_id", "").strip()
        qs = FuelEntry.objects.select_related("truck", "driver")
        if not is_manager(user):
            qs = qs.filter(truck__assigned_driver=user)
        if truck_id:
            qs = qs.filter(truck__truck_id=truck_id)
        return JsonResponse({"success": True, "entries": [
            {"id": e.id, "truck_id": e.truck.truck_id, "driver": e.driver.username,
             "liters": str(e.liters), "total_cost": str(e.total_cost),
             "odometer_km": str(e.odometer_km) if e.odometer_km is not None else None,
             "receipt_url": request.build_absolute_uri(e.receipt.url) if e.receipt else None,
             "created_at": e.created_at.isoformat()} for e in qs[:200]]})
    try:
        if request.content_type and request.content_type.startswith("multipart/form-data"):
            data = request.POST
            receipt = request.FILES.get("receipt")
        else:
            data = json.loads(request.body)
            receipt = None
        truck_id = str(data["truck_id"]).strip()
        liters = money(data["liters"], "liters")
        cost = money(data["total_cost"], "total cost", True)
        odometer = data.get("odometer_km")
        odometer = money(odometer, "odometer", True) if odometer not in (None, "") else None
        if receipt and (receipt.size > 5 * 1024 * 1024 or receipt.content_type not in ("image/jpeg", "image/png", "image/webp")):
            raise ValueError("Receipt must be a JPEG, PNG, or WebP under 5 MB")
        with transaction.atomic():
            truck = Truck.objects.select_for_update().get(truck_id=truck_id)
            if not is_manager(user) and truck.assigned_driver_id != user.id:
                return JsonResponse({"success": False, "error": "Truck not assigned to you"}, status=403)
            if liters > truck.tank_capacity_liters:
                raise ValueError("Fuel entry exceeds tank capacity")
            if truck.estimated_fuel_liters is not None and truck.estimated_fuel_liters + liters > truck.tank_capacity_liters:
                raise ValueError("Fuel addition exceeds estimated free tank space; reconcile tank level first")
            entry = FuelEntry.objects.create(truck=truck, driver=user, liters=liters,
                total_cost=cost, odometer_km=odometer, receipt=receipt)
            if truck.estimated_fuel_liters is not None:
                truck.estimated_fuel_liters += liters
                truck.save(update_fields=["estimated_fuel_liters"])
        return JsonResponse({"success": True, "entry_id": entry.id, "truck": truck_json(truck)}, status=201)
    except Truck.DoesNotExist:
        return JsonResponse({"success": False, "error": "Truck not found"}, status=404)
    except (ValueError, KeyError, TypeError, json.JSONDecodeError) as e:
        return JsonResponse({"success": False, "error": str(e)}, status=400)
