
import json

from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image
from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.authtoken.models import Token

from .models import Truck, FuelEntry, UserProfile


class FleetTestSetup:
    """Shared test setup without inheriting test methods."""

    def setUp(self):
        super().setUp()

        User = get_user_model()

        self.manager = User.objects.create_user(
            username="manager_test",
            password="testpass123"
        )

        self.driver = User.objects.create_user(
            username="driver_test",
            password="testpass123"
        )

        UserProfile.objects.create(
            user=self.manager,
            role="manager",
            approval_status="approved"
        )

        UserProfile.objects.create(
            user=self.driver,
            role="user",
            approval_status="approved"
        )

        self.manager_token = Token.objects.create(
            user=self.manager
        )

        self.driver_token = Token.objects.create(
            user=self.driver
        )

    def auth(self, token):
        return {
            "HTTP_AUTHORIZATION": "Token " + token.key
        }



class SharedFleetTests(FleetTestSetup, TestCase):

    def make_receipt(self):
        buffer = BytesIO()
        Image.new("RGB", (10, 10), "white").save(
            buffer, format="JPEG"
        )
        return SimpleUploadedFile(
            "receipt.jpg",
            buffer.getvalue(),
            content_type="image/jpeg",
        )

    def log_fuel(self, truck_id, token, receipt=True):
        data = {
            "truck_id": truck_id,
            "liters": "10",
            "total_cost": "600",
        }
        if receipt:
            data["receipt"] = self.make_receipt()

        return self.client.post(
            "/api/fuel/",
            data=data,
            **self.auth(token),
        )

    def claim_truck(self, truck_id, token=None):
        return self.client.post(
            "/api/vehicles/claim/",
            data=json.dumps({"truck_id": truck_id}),
            content_type="application/json",
            **self.auth(token or self.driver_token),
        )

    def test_driver_can_see_all_trucks_and_log_fuel(self):
        created = self.client.post(
            "/api/trucks/",
            data=json.dumps({
                "truck_id": "TRUCK-002",
                "name": "Shared truck",
                "tank_capacity_liters": 60,
            }),
            content_type="application/json",
            **self.auth(self.manager_token),
        )
        self.assertEqual(created.status_code, 201, created.content)
        self.assertIsNone(
            created.json()["truck"]["estimated_range_km"]
        )

        listed = self.client.get(
            "/api/trucks/",
            **self.auth(self.driver_token),
        )
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(len(listed.json()["trucks"]), 1)

        claim = self.claim_truck("TRUCK-002")
        self.assertEqual(claim.status_code, 201, claim.content)

        entry = self.log_fuel("TRUCK-002", self.driver_token)
        self.assertEqual(entry.status_code, 201, entry.content)

        saved = FuelEntry.objects.get()
        self.assertEqual(saved.driver, self.driver)
        self.assertTrue(saved.receipt)

        history = self.client.get(
            "/api/fuel/?truck_id=TRUCK-002",
            **self.auth(self.driver_token),
        )
        self.assertEqual(history.status_code, 200)
        self.assertEqual(len(history.json()["entries"]), 1)

    def test_fuel_requires_active_assignment(self):
        Truck.objects.create(
            truck_id="T1", tank_capacity_liters=50
        )
        Truck.objects.create(
            truck_id="T2", tank_capacity_liters=50
        )

        # No assignment.
        response = self.log_fuel("T1", self.driver_token)
        self.assertEqual(response.status_code, 403, response.content)
        self.assertEqual(FuelEntry.objects.count(), 0)

        claim = self.claim_truck("T1")
        self.assertEqual(claim.status_code, 201, claim.content)

        # Cannot log fuel for a different truck.
        response = self.log_fuel("T2", self.driver_token)
        self.assertEqual(response.status_code, 403, response.content)

        # Manager cannot log fuel for the driver's truck.
        response = self.log_fuel("T1", self.manager_token)
        self.assertEqual(response.status_code, 403, response.content)

        # Assigned driver can log fuel.
        response = self.log_fuel("T1", self.driver_token)
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(FuelEntry.objects.count(), 1)

        finished = self.client.post(
            "/api/vehicles/finish/",
            data=json.dumps({}),
            content_type="application/json",
            **self.auth(self.driver_token),
        )
        self.assertEqual(finished.status_code, 200, finished.content)

        # Cannot log fuel after finishing.
        response = self.log_fuel("T1", self.driver_token)
        self.assertEqual(response.status_code, 403, response.content)
        self.assertEqual(FuelEntry.objects.count(), 1)

    def test_fuel_receipt_requires_active_assignment(self):
        Truck.objects.create(
            truck_id="T1", tank_capacity_liters=50
        )

        response = self.log_fuel("T1", self.driver_token)
        self.assertEqual(response.status_code, 403, response.content)
        self.assertEqual(FuelEntry.objects.count(), 0)

    def test_fuel_receipt_is_mandatory(self):
        Truck.objects.create(
            truck_id="T1", tank_capacity_liters=50
        )

        claim = self.claim_truck("T1")
        self.assertEqual(claim.status_code, 201, claim.content)

        response = self.log_fuel(
            "T1", self.driver_token, receipt=False
        )
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn("receipt", response.json()["error"].lower())
        self.assertEqual(FuelEntry.objects.count(), 0)

    def test_invalid_receipt_rejected(self):
        Truck.objects.create(
            truck_id="T1", tank_capacity_liters=50
        )

        claim = self.claim_truck("T1")
        self.assertEqual(claim.status_code, 201, claim.content)

        fake_receipt = SimpleUploadedFile(
            "fake.jpg",
            b"this is not a real image",
            content_type="image/jpeg",
        )

        response = self.client.post(
            "/api/fuel/",
            data={
                "truck_id": "T1",
                "liters": "10",
                "total_cost": "600",
                "receipt": fake_receipt,
            },
            **self.auth(self.driver_token),
        )

        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(FuelEntry.objects.count(), 0)

    def test_driver_cannot_register_truck(self):
        response = self.client.post(
            "/api/trucks/",
            data=json.dumps({
                "truck_id": "NOPE",
                "tank_capacity_liters": 50,
            }),
            content_type="application/json",
            **self.auth(self.driver_token),
        )
        self.assertEqual(response.status_code, 403)

    def test_unauthenticated_access_denied(self):
        self.assertEqual(
            self.client.get("/api/trucks/").status_code, 401
        )
        self.assertEqual(
            self.client.get("/api/fuel/").status_code, 401
        )

    def test_fuel_entry_does_not_fake_current_fuel(self):
        Truck.objects.create(
            truck_id="T1",
            tank_capacity_liters=50,
            estimated_fuel_liters=40,
        )

        claim = self.claim_truck("T1")
        self.assertEqual(claim.status_code, 201, claim.content)

        response = self.log_fuel("T1", self.driver_token)
        self.assertEqual(response.status_code, 201, response.content)

        self.assertIsNone(
            Truck.objects.get(
                truck_id="T1"
            ).estimated_fuel_liters
        )


class GPSLinkTests(FleetTestSetup, TestCase):

    def setUp(self):
        super().setUp()

        Truck.objects.create(
            truck_id="T1",
            name="Truck One",
            tank_capacity_liters=50
        )

    def post_json(self, url, payload, token=None, **headers):
        if token:
            headers.update(self.auth(token))

        return self.client.post(
            url,
            data=json.dumps(payload),
            content_type="application/json",
            **headers
        )

    def test_register_link_track_unlink(self):
        response = self.client.get(
            "/api/gps/fleet/",
            **self.auth(self.driver_token)
        )

        self.assertEqual(
            response.status_code, 200, response.content
        )
        self.assertEqual(response.json()["count"], 0)

        trucks = self.client.get(
            "/api/trucks/",
            **self.auth(self.driver_token)
        ).json()["trucks"]

        self.assertFalse(trucks[0]["gps_linked"])

        response = self.post_json(
            "/api/gps/devices/",
            {"device_id": "ALG-GPS-AABBCCDDEEFF"},
            self.driver_token
        )
        self.assertEqual(response.status_code, 403)

        response = self.post_json(
            "/api/gps/devices/",
            {"device_id": "ALG-GPS-AABBCCDDEEFF"},
            self.manager_token
        )

        self.assertEqual(
            response.status_code, 201, response.content
        )

        key = response.json()["device_key"]

        gps_payload = {
            "truck_id": "T1",
            "latitude": 9.7,
            "longitude": 125.5
        }

        response = self.post_json(
            "/api/gps/",
            gps_payload,
            HTTP_X_DEVICE_ID="ALG-GPS-AABBCCDDEEFF",
            HTTP_X_DEVICE_KEY=key
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["error_code"], "DEVICE_UNLINKED")

        response = self.post_json(
            "/api/gps/devices/link/",
            {
                "device_id": "ALG-GPS-AABBCCDDEEFF",
                "truck_id": "T1"
            },
            self.manager_token
        )
        self.assertEqual(response.status_code, 200)

        trucks = self.client.get(
            "/api/trucks/",
            **self.auth(self.driver_token)
        ).json()["trucks"]

        self.assertTrue(trucks[0]["gps_linked"])

        response = self.client.get(
            "/api/gps/fleet/",
            **self.auth(self.driver_token)
        )
        self.assertEqual(response.json()["count"], 1)
        self.assertFalse(response.json()["trucks"][0]["has_location"])

        response = self.post_json(
            "/api/gps/",
            gps_payload,
            HTTP_X_DEVICE_ID="ALG-GPS-AABBCCDDEEFF",
            HTTP_X_DEVICE_KEY="bad"
        )
        self.assertEqual(response.status_code, 401)

        response = self.post_json(
            "/api/gps/",
            gps_payload,
            HTTP_X_DEVICE_ID="ALG-GPS-AABBCCDDEEFF",
            HTTP_X_DEVICE_KEY=key
        )
        self.assertEqual(
            response.status_code, 201, response.content
        )

        response = self.client.get(
            "/api/gps/fleet/",
            **self.auth(self.driver_token)
        )
        self.assertEqual(response.json()["count"], 1)

        response = self.post_json(
            "/api/gps/devices/unlink/",
            {"device_id": "ALG-GPS-AABBCCDDEEFF"},
            self.manager_token
        )
        self.assertEqual(response.status_code, 200)

        response = self.client.get(
            "/api/gps/fleet/",
            **self.auth(self.driver_token)
        )
        self.assertEqual(response.json()["count"], 0)

        trucks = self.client.get(
            "/api/trucks/",
            **self.auth(self.driver_token)
        ).json()["trucks"]

        self.assertFalse(trucks[0]["gps_linked"])

    def test_unlinked_or_unknown_trucks_not_on_map(self):
        from .models import GPSLocation

        GPSLocation.objects.create(
            truck_id="UNKNOWN",
            latitude=1,
            longitude=2
        )

        GPSLocation.objects.create(
            truck_id="T1",
            latitude=1,
            longitude=2
        )

        response = self.client.get(
            "/api/gps/fleet/",
            **self.auth(self.manager_token)
        )
        self.assertEqual(response.json()["count"], 0)

        response = self.client.get(
            "/api/gps/latest/",
            **self.auth(self.driver_token)
        )
        self.assertEqual(response.status_code, 404)

        response = self.client.get("/api/gps/fleet/")
        self.assertEqual(response.status_code, 401)


class VehicleAssignmentTests(FleetTestSetup, TestCase):
    def setUp(self):
        super().setUp()
        self.truck = Truck.objects.create(truck_id="TRUCK-001", name="Truck One", tank_capacity_liters=60)
        self.other = Truck.objects.create(truck_id="TRUCK-002", name="Truck Two", tank_capacity_liters=60)

    def post_json(self, path, data, token=None):
        return self.client.post(path, data=json.dumps(data), content_type="application/json", **self.auth(token or self.driver_token))

    def test_claim_finish_and_history(self):
        self.assertEqual(len(self.client.get("/api/vehicles/available/", **self.auth(self.driver_token)).json()["trucks"]), 2)
        r = self.post_json("/api/vehicles/claim/", {"truck_id": "TRUCK-001"})
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()["assignment"]["status"], "in_use")
        self.assertEqual(self.client.get("/api/vehicles/my-assignment/", **self.auth(self.driver_token)).json()["assignment"]["truck_id"], "TRUCK-001")
        self.assertEqual(len(self.client.get("/api/vehicles/available/", **self.auth(self.driver_token)).json()["trucks"]), 1)
        self.assertEqual(self.post_json("/api/vehicles/claim/", {"truck_id": "TRUCK-002"}).status_code, 409)
        self.assertEqual(self.post_json("/api/vehicles/claim/", {"truck_id": "TRUCK-001"}, self.manager_token).status_code, 409)
        r = self.post_json("/api/vehicles/finish/", {})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIsNotNone(r.json()["assignment"]["finished_at"])
        self.assertIsNone(self.client.get("/api/vehicles/my-assignment/", **self.auth(self.driver_token)).json()["assignment"])
        self.assertEqual(len(self.client.get("/api/vehicles/available/", **self.auth(self.driver_token)).json()["trucks"]), 2)
        self.assertEqual(len(self.client.get("/api/vehicles/history/", **self.auth(self.driver_token)).json()["assignments"]), 1)

    def test_auth_and_input(self):
        self.assertEqual(self.client.get("/api/vehicles/available/").status_code, 401)
        self.assertEqual(self.post_json("/api/vehicles/claim/", {}).status_code, 400)
        self.assertEqual(self.post_json("/api/vehicles/claim/", {"truck_id": "MISSING"}).status_code, 404)
        self.assertEqual(self.post_json("/api/vehicles/finish/", {}).status_code, 404)

    def test_manager_sees_all_history_driver_sees_own(self):
        self.post_json("/api/vehicles/claim/", {"truck_id": "TRUCK-001"})
        self.assertEqual(len(self.client.get("/api/vehicles/history/", **self.auth(self.manager_token)).json()["assignments"]), 1)
        self.assertEqual(len(self.client.get("/api/vehicles/history/", **self.auth(self.driver_token)).json()["assignments"]), 1)
        self.assertEqual(len(self.client.get("/api/vehicles/status/", **self.auth(self.manager_token)).json()["assignments"]), 1)
