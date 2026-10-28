from django.contrib import admin
from .models import GPSLocation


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
