from django.db import models


class GPSLocation(models.Model):
    truck_id = models.CharField(max_length=50)

    latitude = models.FloatField()
    longitude = models.FloatField()

    satellites = models.IntegerField(null=True, blank=True)
    hdop = models.FloatField(null=True, blank=True)
    speed = models.FloatField(null=True, blank=True)

    timestamp = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.truck_id} - {self.timestamp}"


class GPSDeviceStatus(models.Model):
    truck_id = models.CharField(max_length=50)
    status = models.CharField(max_length=40)
    satellites = models.PositiveIntegerField(default=0)
    timestamp = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.truck_id} - {self.status} - {self.timestamp}"

class GPSDeviceLog(models.Model):
    truck_id = models.CharField(max_length=50, db_index=True)
    level = models.CharField(max_length=10)
    event = models.CharField(max_length=60)
    message = models.CharField(max_length=255)
    uptime_ms = models.BigIntegerField(null=True, blank=True)
    satellites = models.IntegerField(null=True, blank=True)
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-timestamp"]
