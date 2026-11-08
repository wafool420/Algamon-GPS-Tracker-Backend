from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies = [("gps_tracker", "0007_truck_fuelentry")]
    operations = [
        migrations.RemoveField(model_name="truck", name="assigned_driver"),
        migrations.RemoveField(model_name="fuelentry", name="odometer_km"),
        migrations.AlterField(model_name="truck", name="fuel_efficiency_km_per_liter",
                              field=models.DecimalField(max_digits=7, decimal_places=3, default=0)),
    ]
