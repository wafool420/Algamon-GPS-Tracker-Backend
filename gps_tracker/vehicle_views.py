"""Claim/finish vehicle workflow. GPS connectivity is independent of assignment status."""
import json

from django.db import IntegrityError, OperationalError, transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from .auth_views import approved_user, is_manager
from .models import Truck, VehicleAssignment


def auth(request):
    user = approved_user(request)
    if user is None:
        return None, JsonResponse({"success": False, "error": "Unauthorized"}, status=401)
    return user, None

def assignment_json(a):
    return {
        "id": a.pk, "truck_id": a.truck.truck_id, "truck_name": a.truck.name,
        "plate_number": a.truck.plate_number, "employee_id": a.employee_id,
        "employee": a.employee.username, "claimed_at": a.claimed_at.isoformat(),
        "finished_at": a.finished_at.isoformat() if a.finished_at else None,
        "status": "in_use" if a.finished_at is None else "finished",
    }


@require_GET
def available(request):
    user, failure = auth(request)
    if failure is not None: return failure
    busy = VehicleAssignment.objects.filter(finished_at__isnull=True).values("truck_id")
    trucks = Truck.objects.exclude(pk__in=busy).order_by("truck_id")
    return JsonResponse({"success": True, "trucks": [
        {"truck_id": t.truck_id, "name": t.name, "plate_number": t.plate_number}
        for t in trucks
    ]})


@require_GET
def my_assignment(request):
    user, failure = auth(request)
    if failure is not None: return failure
    a = VehicleAssignment.objects.select_related("truck", "employee").filter(
        employee=user, finished_at__isnull=True
    ).first()
    return JsonResponse({"success": True, "assignment": assignment_json(a) if a else None})


@csrf_exempt
@require_POST
def claim(request):
    user, failure = auth(request)
    if failure is not None: return failure
    try:
        data = json.loads(request.body)
        truck_id = data.get("truck_id")
        if not isinstance(truck_id, str) or not truck_id.strip():
            return JsonResponse({"success": False, "error": "truck_id is required"}, status=400)
    except (ValueError, TypeError, AttributeError):
        return JsonResponse({"success": False, "error": "Invalid JSON"}, status=400)
    try:
        with transaction.atomic():
            truck = Truck.objects.filter(truck_id=truck_id.strip()).first()
            if truck is None:
                return JsonResponse({"success": False, "error": "Truck not found"}, status=404)
            if VehicleAssignment.objects.filter(employee=user, finished_at__isnull=True).exists():
                return JsonResponse({"success": False, "error": "Finish using your current vehicle before claiming another"}, status=409)
            if VehicleAssignment.objects.filter(truck=truck, finished_at__isnull=True).exists():
                return JsonResponse({"success": False, "error": "Vehicle is already in use"}, status=409)
            a = VehicleAssignment.objects.create(truck=truck, employee=user)
            return JsonResponse({"success": True, "assignment": assignment_json(a)}, status=201)
    except (IntegrityError, OperationalError):
        return JsonResponse({"success": False, "error": "Vehicle claim conflict; refresh and try again"}, status=409)


@csrf_exempt
@require_POST
def finish(request):
    user, failure = auth(request)
    if failure is not None: return failure
    try:
        with transaction.atomic():
            a = VehicleAssignment.objects.select_for_update().select_related("truck", "employee").filter(
                employee=user, finished_at__isnull=True
            ).first()
            if a is None:
                return JsonResponse({"success": False, "error": "You have no active vehicle assignment"}, status=404)
            a.finished_at = timezone.now()
            a.save(update_fields=["finished_at"])
            return JsonResponse({"success": True, "assignment": assignment_json(a)})
    except OperationalError:
        return JsonResponse({"success": False, "error": "Assignment is busy; try again"}, status=409)


@require_GET
def history(request):
    user, failure = auth(request)
    if failure is not None: return failure
    qs = VehicleAssignment.objects.select_related("truck", "employee")
    if not is_manager(user):
        qs = qs.filter(employee=user)
    truck_id = request.GET.get("truck_id", "").strip()
    if truck_id:
        qs = qs.filter(truck__truck_id=truck_id)
    return JsonResponse({"success": True, "assignments": [assignment_json(a) for a in qs[:200]]})


@require_GET
def status(request):
    user, failure = auth(request)
    if failure is not None: return failure
    active = VehicleAssignment.objects.filter(finished_at__isnull=True).select_related("truck", "employee")
    return JsonResponse({"success": True, "assignments": [assignment_json(a) for a in active]})
