
"""Shared-fleet truck and fuel APIs.

Fuel submissions require an active vehicle assignment
and a valid receipt photo.
"""

import json
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import JsonResponse, FileResponse, Http404
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_GET

from .auth_views import approved_user, is_manager
from .models import Truck, FuelEntry, VehicleAssignment


def number(value, label, zero=False):
    try:
        result = Decimal(str(value))
        if not result.is_finite() or (
            result < 0 if zero else result <= 0
        ):
            raise ValueError()
        return result
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(f"Enter a valid {label}.")


def truck_json(truck):
    fuel = truck.estimated_fuel_liters
    efficiency = truck.fuel_efficiency_km_per_liter

    # Uncalibrated efficiency must not imply a reliable range.
    range_km = (
        fuel * efficiency
        if fuel is not None and efficiency and efficiency > 0
        else None
    )

    return {
        "truck_id": truck.truck_id,
        "name": truck.name,
        "plate_number": truck.plate_number,
        "tank_capacity_liters": str(truck.tank_capacity_liters),
        "estimated_fuel_liters": (
            str(fuel) if fuel is not None else None
        ),
        "fuel_efficiency_km_per_liter": (
            str(efficiency)
            if efficiency and efficiency > 0
            else None
        ),
        "estimated_range_km": (
            str(range_km.quantize(Decimal("0.01")))
            if range_km is not None
            else None
        ),
        "gps_linked": hasattr(truck, "gps_device"),
        "gps_device_id": (
            truck.gps_device.device_id
            if hasattr(truck, "gps_device")
            else None
        ),
    }


@csrf_exempt
@require_http_methods(["GET", "POST"])
def trucks(request):
    user = approved_user(request)

    if not user:
        return JsonResponse(
            {"success": False, "error": "Unauthorized"},
            status=401,
        )

    if request.method == "GET":
        return JsonResponse({
            "success": True,
            "trucks": [
                truck_json(t)
                for t in Truck.objects.select_related(
                    "gps_device"
                ).order_by("truck_id")
            ],
        })

    if not is_manager(user):
        return JsonResponse(
            {
                "success": False,
                "error": "Manager access required",
            },
            status=403,
        )

    try:
        data = json.loads(request.body)

        truck_id = str(data["truck_id"]).strip()

        if not truck_id or len(truck_id) > 50:
            raise ValueError(
                "Truck ID must be 1–50 characters."
            )

        capacity = number(
            data["tank_capacity_liters"],
            "tank capacity",
        )

        if capacity > Decimal("999999.99"):
            raise ValueError("Tank capacity is too large.")

        fuel_value = data.get("estimated_fuel_liters")

        fuel = (
            number(fuel_value, "initial fuel", zero=True)
            if fuel_value not in (None, "")
            else None
        )

        if fuel is not None and fuel > capacity:
            raise ValueError(
                "Initial fuel exceeds tank capacity."
            )

        efficiency_value = data.get(
            "fuel_efficiency_km_per_liter"
        )

        efficiency = (
            number(efficiency_value, "fuel efficiency")
            if efficiency_value not in (None, "")
            else Decimal("0")
        )

        if efficiency > Decimal("9999.999"):
            raise ValueError(
                "Fuel efficiency is too large."
            )

        truck = Truck.objects.create(
            truck_id=truck_id,
            name=str(data.get("name") or "").strip()[:100],
            plate_number=str(
                data.get("plate_number") or ""
            ).strip()[:30],
            tank_capacity_liters=capacity,
            estimated_fuel_liters=fuel,
            fuel_efficiency_km_per_liter=efficiency,
        )

        return JsonResponse(
            {
                "success": True,
                "truck": truck_json(truck),
            },
            status=201,
        )

    except IntegrityError:
        return JsonResponse(
            {
                "success": False,
                "error": "Truck ID already exists",
            },
            status=409,
        )

    except (
        ValueError,
        KeyError,
        TypeError,
        json.JSONDecodeError,
    ) as exc:
        return JsonResponse(
            {
                "success": False,
                "error": str(exc),
            },
            status=400,
        )


def entry_json(entry):
    return {
        "id": entry.pk,
        "truck_id": entry.truck.truck_id,
        "driver": entry.driver.username,
        "liters": str(entry.liters),
        "total_cost": str(entry.total_cost),
        "receipt_url": (
            f"/api/fuel/{entry.pk}/receipt/"
            if entry.receipt
            else None
        ),
        "created_at": entry.created_at.isoformat(),
    }


@csrf_exempt
@require_http_methods(["GET", "POST"])
def fuel_entries(request):
    user = approved_user(request)

    if not user:
        return JsonResponse(
            {
                "success": False,
                "error": "Unauthorized",
            },
            status=401,
        )

    # Fuel history remains accessible.
    if request.method == "GET":
        qs = FuelEntry.objects.select_related(
            "truck", "driver"
        )

        truck_id = request.GET.get(
            "truck_id", ""
        ).strip()

        if truck_id:
            qs = qs.filter(
                truck__truck_id=truck_id
            )

        return JsonResponse({
            "success": True,
            "entries": [
                entry_json(e) for e in qs[:200]
            ],
        })

    try:
        # Fuel entries must include a receipt upload.
        if (
            request.content_type
            and request.content_type.startswith(
                "multipart/form-data"
            )
        ):
            data = request.POST
            receipt = request.FILES.get("receipt")
        else:
            data = json.loads(request.body)
            receipt = None

        truck_id = str(data["truck_id"]).strip()

        liters = number(
            data["liters"], "liters"
        )

        cost = number(
            data["total_cost"],
            "total cost",
            zero=True,
        )

        if (
            liters > Decimal("999999.99")
            or cost > Decimal("9999999999.99")
        ):
            raise ValueError(
                "Fuel quantity or cost is too large."
            )

        # Receipt is mandatory.
        if receipt is None:
            return JsonResponse(
                {
                    "success": False,
                    "error": (
                        "A fuel receipt photo is required."
                    ),
                },
                status=400,
            )

        # Maximum upload size: 5 MB.
        if receipt.size > 5 * 1024 * 1024:
            raise ValueError(
                "Receipt must be under 5 MB."
            )

        # Verify the actual image contents.
        from PIL import Image, UnidentifiedImageError

        try:
            image = Image.open(receipt)
            image.verify()

            if image.format not in (
                "JPEG", "PNG", "WEBP"
            ):
                raise ValueError(
                    "Receipt must be a JPEG, PNG, "
                    "or WebP image."
                )

            receipt.seek(0)

        except (
            UnidentifiedImageError,
            OSError,
            ValidationError,
        ):
            raise ValueError(
                "Receipt is not a valid image."
            )

        with transaction.atomic():
            truck = (
                Truck.objects.select_for_update()
                .get(truck_id=truck_id)
            )

            # Only the employee currently using the truck
            # is allowed to record fuel purchases.
            assigned = VehicleAssignment.objects.filter(
                truck=truck,
                employee=user,
                finished_at__isnull=True,
            ).exists()

            if not assigned:
                return JsonResponse(
                    {
                        "success": False,
                        "error": (
                            "You can only record fuel for "
                            "a vehicle currently assigned "
                            "to you."
                        ),
                    },
                    status=403,
                )

            if liters > truck.tank_capacity_liters:
                raise ValueError(
                    "Fuel amount exceeds tank capacity."
                )

            # Save the fuel record with its receipt.
            entry = FuelEntry.objects.create(
                truck=truck,
                driver=user,
                liters=liters,
                total_cost=cost,
                receipt=receipt,
            )

            # Fuel balance cannot be accurately inferred
            # from fuel purchases alone.
            if truck.estimated_fuel_liters is not None:
                truck.estimated_fuel_liters = None
                truck.save(
                    update_fields=[
                        "estimated_fuel_liters"
                    ]
                )

        return JsonResponse(
            {
                "success": True,
                "entry_id": entry.pk,
                "entry": entry_json(entry),
            },
            status=201,
        )

    except Truck.DoesNotExist:
        return JsonResponse(
            {
                "success": False,
                "error": "Truck not found",
            },
            status=404,
        )

    except (
        ValueError,
        KeyError,
        TypeError,
        json.JSONDecodeError,
    ) as exc:
        return JsonResponse(
            {
                "success": False,
                "error": str(exc),
            },
            status=400,
        )


@require_GET
def fuel_receipt(request, entry_id):
    if not approved_user(request):
        return JsonResponse(
            {
                "success": False,
                "error": "Unauthorized",
            },
            status=401,
        )

    entry = FuelEntry.objects.filter(
        pk=entry_id
    ).first()

    if not entry or not entry.receipt:
        raise Http404("Receipt not found")

    try:
        return FileResponse(
            entry.receipt.open("rb"),
            content_type="application/octet-stream",
            as_attachment=True,
            filename=f"receipt-{entry.pk}",
        )

    except OSError:
        raise Http404("Receipt not found")
