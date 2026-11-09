
from django.contrib import admin
from django.apps import apps

from .models import GPSLocation, UserProfile


# ==========================================
# GPS LOCATION ADMIN
# ==========================================

@admin.register(GPSLocation)
class GPSLocationAdmin(admin.ModelAdmin):
    list_display = (
        "truck_id",
        "latitude",
        "longitude",
        "satellites",
        "speed",
        "timestamp",
    )

    list_filter = ("truck_id",)
    search_fields = ("truck_id",)
    ordering = ("-timestamp",)


# ==========================================
# USER PROFILE ADMIN
# SUPERUSER ONLY
# ==========================================

@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = (
        "user",
        "role",
        "approval_status",
        "approved_by",
        "approved_at",
    )

    list_filter = ("role", "approval_status")

    search_fields = (
        "user__username",
        "user__email",
    )

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser


# ==========================================
# REGISTER ALL REMAINING MODELS
# ==========================================

app_config = apps.get_app_config("gps_tracker")

for model in app_config.get_models():

    # Skip models already registered
    if model in admin.site._registry:
        continue

    admin.site.register(model)
