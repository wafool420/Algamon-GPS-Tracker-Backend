from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("gps_tracker", "0009_gpsdevice"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="VehicleAssignment",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("claimed_at", models.DateTimeField(auto_now_add=True)),
                ("finished_at", models.DateTimeField(blank=True, null=True)),
                ("employee", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="vehicle_assignments", to=settings.AUTH_USER_MODEL)),
                ("truck", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="assignments", to="gps_tracker.truck")),
            ],
            options={"ordering": ["-claimed_at", "-id"]},
        ),
        migrations.AddConstraint(model_name="vehicleassignment", constraint=models.UniqueConstraint(fields=("truck",), condition=models.Q(finished_at__isnull=True), name="one_active_assignment_per_truck")),
        migrations.AddConstraint(model_name="vehicleassignment", constraint=models.UniqueConstraint(fields=("employee",), condition=models.Q(finished_at__isnull=True), name="one_active_assignment_per_employee")),
    ]
