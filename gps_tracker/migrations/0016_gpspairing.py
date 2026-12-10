from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('gps_tracker', '0015_archivebatch_archivedrecord')]
    operations = [migrations.CreateModel(name='GPSPairing', fields=[
        ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
        ('device_id', models.CharField(max_length=80, unique=True)),
        ('secret_hash', models.CharField(max_length=64, unique=True)),
        ('last_poll_at', models.DateTimeField(blank=True, null=True)),
        ('approval_nonce', models.CharField(blank=True, default='', max_length=64)),
        ('approved_until', models.DateTimeField(blank=True, null=True)),
        ('confirmed_at', models.DateTimeField(blank=True, null=True)),
        ('issued_device_pk', models.PositiveBigIntegerField(blank=True, null=True)),
    ])]
