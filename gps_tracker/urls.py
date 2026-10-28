
from django.urls import path
from . import views
from .views import receive_gps_log, latest_gps_logs, diagnostics_page


urlpatterns = [
    path("gps/", views.receive_gps, name="receive_gps"),
    path("gps/latest/", views.latest_gps, name="latest_gps"),

    path(
        "gps/status/",
        views.receive_gps_status,
        name="receive_gps_status"
    ),
    path(
        "gps/status/latest/",
        views.latest_gps_status,
        name="latest_gps_status"
    ),
    path("gps/logs/", receive_gps_log),
    path("gps/logs/latest/", latest_gps_logs),
    path("gps/diagnostics/", diagnostics_page, name="diagnostics"),
]
