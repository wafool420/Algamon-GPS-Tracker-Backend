
from django.db import models
from django.conf import settings
from django.utils import timezone
from django.db.models.functions import Coalesce


class GPSLocation(models.Model):
    truck_id = models.CharField(max_length=50)

    latitude = models.FloatField()
    longitude = models.FloatField()

    satellites = models.IntegerField(null=True, blank=True)
    hdop = models.FloatField(null=True, blank=True)
    speed = models.FloatField(null=True, blank=True)

    timestamp = models.DateTimeField(auto_now_add=True)

    recorded_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
    )

    recovered_from_storage = models.BooleanField(
        default=False,
    )

    class Meta:
        ordering = ["-timestamp", "-id"]

        indexes = [
            models.Index(fields=["truck_id", "-timestamp"]),

            models.Index(
                models.F("truck_id"),
                Coalesce("recorded_at", "timestamp"),
                models.F("id"),
                name="gps_truck_event_time_idx",
            ),
        ]

        constraints = [
            models.UniqueConstraint(
                fields=["truck_id", "recorded_at"],
                condition=models.Q(recorded_at__isnull=False),
                name="unique_truck_recorded_gps_time",
            ),
        ]

    def __str__(self):
        return f"{self.truck_id} - {self.timestamp}"




class GPSDeviceStatus(models.Model):
    truck_id = models.CharField(max_length=50)
    status = models.CharField(max_length=40)
    satellites = models.PositiveIntegerField(default=0)
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(
                fields=["truck_id", "-timestamp", "-id"],
                name="gps_status_truck_time_idx",
            ),
            models.Index(
                fields=["timestamp"],
                name="gps_status_cleanup_idx",
            ),
        ]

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

        indexes = [
            models.Index(
                fields=["truck_id", "event", "-timestamp", "-id"],
                name="gps_log_truck_event_idx",
            ),
            models.Index(
                fields=["timestamp"],
                name="gps_log_cleanup_idx",
            ),
        ]

    def __str__(self):
        return f"{self.truck_id} - {self.event} - {self.timestamp}"


class UserProfile(models.Model):
    ROLE_CHOICES = [
        ("user", "User"),
        ("manager", "Manager"),
    ]

    APPROVAL_CHOICES = [
        ("pending", "Pending"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
    ]

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="profile",
    )

    role = models.CharField(
        max_length=10,
        choices=ROLE_CHOICES,
        default="user",
    )

    approval_status = models.CharField(
        max_length=10,
        choices=APPROVAL_CHOICES,
        default="pending",
    )

    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_accounts",
    )

    approved_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    def __str__(self):
        return (
            f"{self.user.username} - "
            f"{self.role} ({self.approval_status})"
        )


class GoogleAccount(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="google_account",
    )

    google_sub = models.CharField(
        max_length=255,
        unique=True,
    )

    def __str__(self):
        return self.user.username


class Truck(models.Model):
    truck_id = models.CharField(max_length=50, unique=True)
    plate_number = models.CharField(max_length=30, blank=True)
    name = models.CharField(max_length=100, blank=True)

    tank_capacity_liters = models.DecimalField(
        max_digits=8,
        decimal_places=2,
    )

    fuel_efficiency_km_per_liter = models.DecimalField(
        max_digits=7,
        decimal_places=3,
        default=0,
    )

    estimated_fuel_liters = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
    )

    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.truck_id


class FuelEntry(models.Model):
    truck = models.ForeignKey(
        Truck,
        on_delete=models.PROTECT,
        related_name="fuel_entries",
    )

    driver = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="fuel_entries",
    )

    liters = models.DecimalField(
        max_digits=8,
        decimal_places=2,
    )

    total_cost = models.DecimalField(
        max_digits=12,
        decimal_places=2,
    )

    receipt = models.ImageField(
        upload_to="fuel_receipts/%Y/%m/",
        null=True,
        blank=True,
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]


class GPSDevice(models.Model):
    """One installed tracker per truck."""

    device_id = models.CharField(
        max_length=80,
        unique=True,
    )

    truck = models.OneToOneField(
        Truck,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="gps_device",
    )

    api_key_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    # Last authenticated heartbeat from this device.
    last_seen_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
    )

    @property
    def is_online(self):
        if self.last_seen_at is None:
            return False

        elapsed = (
            timezone.now() - self.last_seen_at
        ).total_seconds()

        return 0 <= elapsed <= 60

    def __str__(self):
        return self.device_id


class VehicleAssignment(models.Model):
    """Historical employee usage."""

    truck = models.ForeignKey(
        Truck,
        on_delete=models.PROTECT,
        related_name="assignments",
    )

    employee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="vehicle_assignments",
    )

    claimed_at = models.DateTimeField(auto_now_add=True)

    finished_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    class Meta:
        ordering = ["-claimed_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["truck"],
                condition=models.Q(finished_at__isnull=True),
                name="one_active_assignment_per_truck",
            ),
            models.UniqueConstraint(
                fields=["employee"],
                condition=models.Q(finished_at__isnull=True),
                name="one_active_assignment_per_employee",
            ),
        ]

    def __str__(self):
        return (
            f"{self.truck.truck_id} / "
            f"{self.employee.username}"
        )


# ==========================================
# REMOTE CONFIGURATION PORTAL COMMANDS
# ==========================================

class PortalCommand(models.Model):
    """Remote portal request for one specific GPS device."""

    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("delivered", "Delivered"),
        ("opened", "Opened"),
        ("expired", "Expired"),
        ("failed", "Failed"),
        ("cancelled", "Cancelled"),
    ]

    device = models.ForeignKey(
        GPSDevice,
        on_delete=models.CASCADE,
        related_name="portal_commands",
    )

    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="portal_commands",
    )

    status = models.CharField(
        max_length=12,
        choices=STATUS_CHOICES,
        default="pending",
        db_index=True,
    )

    portal_password = models.CharField(
        max_length=63,
        blank=True,
        default="",
    )

    duration = models.PositiveIntegerField(
        default=60,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    expires_at = models.DateTimeField(
        db_index=True,
    )

    delivered_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    opened_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    @property
    def is_expired(self):
        return timezone.now() >= self.expires_at

    class Meta:
        ordering = ["-created_at", "-id"]

        indexes = [
            models.Index(
                fields=["device", "status", "-created_at"],
                name="portal_device_status_idx",
            ),
        ]

        constraints = [
            models.UniqueConstraint(
                fields=["device"],
                condition=models.Q(
                    status__in=["pending", "delivered"]
                ),
                name="one_active_portal_cmd_device",
            ),
        ]

    def __str__(self):
        return (
            f"{self.device.device_id} - "
            f"Portal #{self.pk} - {self.status}"
        )

# ==========================================
# GPS ARCHIVE MANAGEMENT
# ==========================================

class ArchiveBatch(models.Model):

    CATEGORY_CHOICES = [
        ("gps_locations", "GPS Locations"),
        ("power_events", "Power Events"),
        ("error_logs", "Errors and Warnings"),
    ]

    batch_id = models.CharField(
        max_length=32,
        unique=True,
    )

    category = models.CharField(
        max_length=30,
        choices=CATEGORY_CHOICES,
    )

    model_label = models.CharField(max_length=100)

    file_path = models.CharField(
        max_length=500,
        unique=True,
    )

    record_count = models.PositiveBigIntegerField()

    sha256 = models.CharField(max_length=64)

    content_sha256 = models.CharField(max_length=64)

    format_version = models.PositiveIntegerField(
        default=2,
    )

    compressed_bytes = models.PositiveBigIntegerField()

    created_at = models.DateTimeField(default=timezone.now)

    verified = models.BooleanField(default=False)

    class Meta:
        ordering = ["-created_at"]

        indexes = [
            models.Index(
                fields=["category", "-created_at"],
                name="archive_category_time_idx",
            ),
        ]

    def __str__(self):
        return (
            f"{self.category} - "
            f"{self.record_count} records"
        )


class ArchivedRecord(models.Model):

    batch = models.ForeignKey(
        ArchiveBatch,
        on_delete=models.PROTECT,
        related_name="records",
    )

    model_label = models.CharField(max_length=100)

    source_id = models.PositiveBigIntegerField()

    truck_id = models.CharField(max_length=50)

    recorded_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    event_time = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["model_label", "source_id"],
                name="unique_archived_source_record",
            ),
        ]

        indexes = [
            models.Index(
                fields=[
                    "model_label",
                    "truck_id",
                    "recorded_at",
                ],
                name="archive_gps_duplicate_idx",
            ),
            models.Index(
                fields=[
                    "model_label",
                    "truck_id",
                    "event_time",
                ],
                name="archive_truck_event_idx",
            ),
        ]

    def __str__(self):
        return (
            f"{self.model_label} - "
            f"#{self.source_id}"
        )

class GPSPairing(models.Model):
    """Factory-provisioned identity; independent of deletable GPSDevice."""
    device_id = models.CharField(max_length=80, unique=True)
    secret_hash = models.CharField(max_length=64, unique=True)
    last_poll_at = models.DateTimeField(null=True, blank=True)
    approval_nonce = models.CharField(max_length=64, blank=True, default="")
    approved_until = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    issued_device_pk = models.PositiveBigIntegerField(null=True, blank=True)
