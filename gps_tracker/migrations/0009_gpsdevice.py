from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):
    dependencies = [("gps_tracker", "0008_shared_trucks_simplified_fuel")]
    operations = [
        migrations.CreateModel(
            name="GPSDevice",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("device_id", models.CharField(max_length=80, unique=True)),
                ("api_key_hash", models.CharField(max_length=64)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("truck", models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="gps_device", to="gps_tracker.truck")),
            ],
        ),
    ]
