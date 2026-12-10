from datetime import timedelta
from django.test import TestCase
from django.utils import timezone
from .tests import FleetTestSetup
from .models import GPSDevice, GPSPairing
from .pairing_views import digest


class PairingTests(FleetTestSetup, TestCase):
    device_id = 'ALG-GPS-123456789ABC'
    code = '0123456789ABCDEF0123456789ABCDEF'

    def setUp(self):
        super().setUp()
        self.pair = GPSPairing.objects.create(device_id=self.device_id, secret_hash=digest(self.code))

    def poll(self, code=None, device_id=None):
        return self.client.post('/api/gps/pairing/poll/', {}, content_type='application/json',
                                HTTP_X_DEVICE_ID=device_id or self.device_id,
                                HTTP_X_PAIRING_SECRET=code or self.code)

    def approve(self, token=None):
        return self.client.post('/api/gps/pairing/approve/', {'pairing_code': self.code},
                                content_type='application/json', **self.auth(token or self.manager_token))

    def test_pending_does_not_create_device(self):
        self.assertEqual(self.poll().status_code, 202)
        self.assertFalse(GPSDevice.objects.exists())

    def test_wrong_secret_or_identity(self):
        self.assertEqual(self.poll('F'*32).status_code, 401)
        self.assertEqual(self.poll(device_id='ALG-GPS-000000000000').status_code, 401)

    def test_driver_cannot_approve(self):
        self.assertEqual(self.approve(self.driver_token).status_code, 403)

    def test_repeat_delivery_and_confirmation_before_link(self):
        self.assertEqual(self.approve().status_code, 200)
        first = self.poll().json()['device_key']
        self.assertEqual(len(first), 43)
        self.assertEqual(self.poll().json()['device_key'], first)
        response = self.client.post('/api/gps/status/', {'status':'gps_fixed'}, content_type='application/json',
                                    HTTP_X_DEVICE_ID=self.device_id, HTTP_X_DEVICE_KEY=first)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()['error_code'], 'DEVICE_UNLINKED')
        self.pair.refresh_from_db()
        self.assertIsNotNone(self.pair.confirmed_at)
        self.assertEqual(self.poll().status_code, 409)
        self.assertNotIn('device_key', self.poll().json())

    def test_existing_manual_key_protected(self):
        GPSDevice.objects.create(device_id=self.device_id, api_key_hash=digest('existing-key'))
        self.assertEqual(self.approve().status_code, 409)
        self.assertEqual(self.poll().status_code, 409)
        self.assertEqual(GPSDevice.objects.get().api_key_hash, digest('existing-key'))

    def test_expired_approval(self):
        self.approve()
        GPSPairing.objects.update(approved_until=timezone.now()-timedelta(seconds=1))
        self.assertEqual(self.poll().status_code, 202)
        self.assertFalse(GPSDevice.objects.exists())

    def test_deleted_registration_requires_new_approval(self):
        self.approve()
        old = self.poll().json()['device_key']
        GPSDevice.objects.all().delete()
        self.assertEqual(self.poll().status_code, 202)
        self.assertEqual(self.approve().status_code, 200)
        self.assertNotEqual(self.poll().json()['device_key'], old)

    def test_status_is_manager_only_and_never_returns_key(self):
        self.approve()
        self.poll()
        url = '/api/gps/pairing/status/?device_id='+self.device_id
        self.assertEqual(self.client.get(url, **self.auth(self.driver_token)).status_code, 403)
        response = self.client.get(url, **self.auth(self.manager_token))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('device_key', response.json())
