import json
import hashlib

from datetime import timedelta

from django.test import TestCase, Client
from django.utils import timezone

from gps_tracker.models import (
    Truck,
    GPSDevice,
    GPSLocation,
    ArchiveBatch,
    ArchivedRecord,
)


class GPSArchiveDuplicateTests(TestCase):

    def setUp(self):
        self.client = Client()

        self.truck = Truck.objects.create(
            truck_id="ARCHIVE-API-TEST",
            name="Archive Test Truck",
            tank_capacity_liters=100,
        )

        self.device_key = "archive-test-key"

        self.device = GPSDevice.objects.create(
            device_id="ARCHIVE-TEST-DEVICE",
            truck=self.truck,
            api_key_hash=hashlib.sha256(
                self.device_key.encode()
            ).hexdigest(),
        )

        self.recorded_at = (
            timezone.now() - timedelta(days=120)
        )

        self.payload = {
            "latitude": 9.789,
            "longitude": 125.495,
            "satellites": 8,
            "hdop": 0.9,
            "speed": 0,
            "recorded_at": self.recorded_at.isoformat(),
            "recovered_from_storage": True,
        }

    def upload(self, payload=None):
        return self.client.post(
            "/api/gps/",
            data=json.dumps(
                self.payload if payload is None else payload
            ),
            content_type="application/json",
            HTTP_X_DEVICE_ID=self.device.device_id,
            HTTP_X_DEVICE_KEY=self.device_key,
        )

    def create_archive_index(self, verified=True):
        batch = ArchiveBatch.objects.create(
            batch_id="a" * 32,
            category="gps_locations",
            model_label=GPSLocation._meta.label,
            file_path="gps_locations/test.csv.gz",
            record_count=1,
            sha256="a" * 64,
            content_sha256="b" * 64,
            format_version=2,
            compressed_bytes=100,
            verified=verified,
        )

        return ArchivedRecord.objects.create(
            batch=batch,
            model_label=GPSLocation._meta.label,
            source_id=999999,
            truck_id=self.truck.truck_id,
            recorded_at=self.recorded_at,
            event_time=self.recorded_at,
        )

    def test_new_gps_upload(self):
        response = self.upload()

        self.assertEqual(response.status_code, 201)
        self.assertEqual(GPSLocation.objects.count(), 1)
        self.assertFalse(response.json()["duplicate"])

    def test_active_duplicate(self):
        self.upload()
        response = self.upload()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["duplicate"])
        self.assertEqual(GPSLocation.objects.count(), 1)

    def test_archived_duplicate(self):
        self.create_archive_index()

        response = self.upload()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["duplicate"])
        self.assertTrue(response.json()["archived"])
        self.assertEqual(response.json()["id"], 999999)
        self.assertEqual(GPSLocation.objects.count(), 0)

    def test_unverified_archive(self):
        self.create_archive_index(verified=False)

        response = self.upload()

        self.assertEqual(response.status_code, 201)
        self.assertEqual(GPSLocation.objects.count(), 1)

    def test_new_record_with_existing_archive(self):
        self.create_archive_index()

        payload = self.payload.copy()
        payload["recorded_at"] = (
            self.recorded_at + timedelta(seconds=10)
        ).isoformat()

        response = self.upload(payload)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(GPSLocation.objects.count(), 1)

    def test_legacy_upload(self):
        payload = self.payload.copy()
        payload.pop("recorded_at")

        response = self.upload(payload)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(GPSLocation.objects.count(), 1)

    def test_active_record_recovery_flag_upgrade(self):
        payload = self.payload.copy()
        payload["recovered_from_storage"] = False

        response = self.upload(payload)
        self.assertEqual(response.status_code, 201)

        response = self.upload()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["duplicate"])
        self.assertTrue(
            GPSLocation.objects.get().recovered_from_storage
        )
        self.assertEqual(GPSLocation.objects.count(), 1)

    def test_recovery_flag_not_downgraded(self):
        self.upload()

        payload = self.payload.copy()
        payload["recovered_from_storage"] = False

        response = self.upload(payload)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            GPSLocation.objects.get().recovered_from_storage
        )
        self.assertEqual(GPSLocation.objects.count(), 1)

    def test_archive_from_different_truck(self):
        archived = self.create_archive_index()
        archived.truck_id = "DIFFERENT-TRUCK"
        archived.save(update_fields=["truck_id"])

        response = self.upload()

        self.assertEqual(response.status_code, 201)
        self.assertEqual(GPSLocation.objects.count(), 1)

    def test_active_record_takes_priority(self):
        response = self.upload()
        self.assertEqual(response.status_code, 201)

        archived = self.create_archive_index()
        archived.source_id = GPSLocation.objects.get().id
        archived.save(update_fields=["source_id"])

        response = self.upload()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["duplicate"])
        self.assertFalse(
            response.json().get("archived", False)
        )
        self.assertEqual(GPSLocation.objects.count(), 1)