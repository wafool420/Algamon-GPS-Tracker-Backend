
from django.urls import path

from . import views
from . import auth_views
from . import vehicle_views
from . import gps_device_views
from . import fuel_views
from . import portal_views, pairing_views

from .views import (
    receive_gps_log,
    latest_gps_logs,
    diagnostics_page,
)


urlpatterns = [
    path("gps/pairing/poll/", pairing_views.poll),
    path("gps/pairing/approve/", pairing_views.approve),
    path("gps/pairing/status/", pairing_views.status),
    # ========================================================
    # VEHICLES
    # ========================================================
    path(
        "vehicles/available/",
        vehicle_views.available,
        name="vehicle_available",
    ),
    path(
        "vehicles/my-assignment/",
        vehicle_views.my_assignment,
        name="vehicle_my_assignment",
    ),
    path(
        "vehicles/claim/",
        vehicle_views.claim,
        name="vehicle_claim",
    ),
    path(
        "vehicles/finish/",
        vehicle_views.finish,
        name="vehicle_finish",
    ),
    path(
        "vehicles/history/",
        vehicle_views.history,
        name="vehicle_history",
    ),
    path(
        "vehicles/status/",
        vehicle_views.status,
        name="vehicle_status",
    ),

    # ========================================================
    # GPS DEVICES
    # ========================================================
    path(
        "gps/devices/",
        gps_device_views.devices,
        name="gps_devices",
    ),
    path(
        "gps/devices/link/",
        gps_device_views.link_device,
        name="gps_link_device",
    ),
    path(
        "gps/devices/unlink/",
        gps_device_views.unlink_device,
        name="gps_unlink_device",
    ),
    path(
        "gps/devices/regenerate-key/",
        gps_device_views.regenerate_device_key,
        name="gps_regenerate_device_key",
    ),

    # Remote configuration portal (manager only).
    path(
        "gps/devices/portal/",
        portal_views.device_portal,
        name="gps_device_portal",
    ),

    # ========================================================
    # TRUCKS AND FUEL
    # ========================================================
    path(
        "trucks/",
        fuel_views.trucks,
        name="trucks",
    ),
    path(
        "fuel/",
        fuel_views.fuel_entries,
        name="fuel_entries",
    ),
    path(
        "fuel/<int:entry_id>/receipt/",
        fuel_views.fuel_receipt,
        name="fuel_receipt",
    ),

    # ========================================================
    # GPS LOCATION
    # ========================================================
    path(
        "gps/",
        views.receive_gps,
        name="receive_gps",
    ),
    path(
        "gps/latest/",
        views.latest_gps,
        name="latest_gps",
    ),
    path(
        "gps/fleet/",
        views.fleet_locations,
        name="fleet_locations",
    ),
    path(
    "gps/history/",
    views.truck_history,
    name="truck_history",
    ),
    path(
        "gps/timeline-dates/",
        views.timeline_dates,
        name="gps_timeline_dates",
    ),

    # ========================================================
    # GPS STATUS
    # ========================================================
    path(
        "gps/status/",
        views.receive_gps_status,
        name="receive_gps_status",
    ),
    path(
        "gps/status/latest/",
        views.latest_gps_status,
        name="latest_gps_status",
    ),

    # ========================================================
    # GPS POWER EVENTS
    # ========================================================
    path(
        "gps/power-events/",
        views.power_events,
        name="gps_power_events",
    ),

    # ========================================================
    # GPS DIAGNOSTICS
    # ========================================================

    # New compatibility endpoint for ESP32 firmware.
    path(
        "gps/log/",
        receive_gps_log,
        name="receive_gps_log",
    ),

    # Preserve original endpoint.
    path(
        "gps/logs/",
        receive_gps_log,
        name="receive_gps_logs",
    ),

    # Read diagnostic history (approved users).
    path(
        "gps/logs/latest/",
        latest_gps_logs,
        name="latest_gps_logs",
    ),

    # Existing diagnostics HTML page.
    path(
        "gps/diagnostics/",
        diagnostics_page,
        name="diagnostics",
    ),

    # ========================================================
    # AUTHENTICATION
    # ========================================================
    path(
        "auth/register/",
        auth_views.register,
        name="register",
    ),
    path(
        "auth/login/",
        auth_views.login,
        name="login",
    ),
    path(
        "auth/logout/",
        auth_views.logout,
        name="logout",
    ),
    path(
        "auth/pending/",
        auth_views.pending_accounts,
        name="pending_accounts",
    ),
    path(
        "auth/review/<int:user_id>/",
        auth_views.review_account,
        name="review_account",
    ),
    path(
        "auth/delete-rejected/",
        auth_views.delete_rejected_account,
        name="delete_rejected_account",
    ),
    path(
        "auth/google/",
        auth_views.google_login,
        name="google_login",
    ),
    path(
        "auth/google/complete/",
        auth_views.complete_google_profile,
        name="complete_google_profile",
    ),
]
