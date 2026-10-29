from django.contrib import admin
from .models import GPSLocation, UserProfile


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
    search_fields = ("user__username", "user__email")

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