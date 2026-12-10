from getpass import getpass
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError
from gps_tracker.models import GPSPairing
from gps_tracker.gps_device_views import validate_device_id
from gps_tracker.pairing_views import normalize_secret, digest


class Command(BaseCommand):
    help = 'Provision a factory GPS pairing identity. Secret entered privately.'

    def add_arguments(self, parser):
        parser.add_argument('device_id')

    def handle(self, *args, **options):
        try:
            device_id = validate_device_id(options['device_id'])
            code = normalize_secret(getpass('Factory pairing secret: '))
            GPSPairing.objects.create(device_id=device_id, secret_hash=digest(code))
        except (ValueError, IntegrityError) as exc:
            raise CommandError('Invalid or already provisioned identity') from exc
        self.stdout.write(self.style.SUCCESS(f'Provisioned {device_id}'))
