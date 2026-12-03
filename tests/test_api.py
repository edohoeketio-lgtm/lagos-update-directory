"""
In-memory integration tests for DirectoryAppHandler (Zero socket dependencies).
Tests HTTP routing, request parsing, database integration, and responses
with full temp DB/UPLOAD_DIR/env/rate-limiter isolation.
"""
import io
import json
import os
import tempfile
import unittest
from unittest.mock import patch
import uuid

from server import config, db as db_mod, email_service as email_mod, validators as val_mod
from server.app import DirectoryAppHandler, admin_limiter
from server.config import BASE_DIR
from server.db import init_db
from server.rate_limiter import limiter


class MockServer:
    """Mock socketserver for handler instantiation."""
    pass


class FakeSocket:
    def makefile(self, *args, **kwargs):
        return io.BytesIO()


class InMemHandler(DirectoryAppHandler):
    """Subclass of DirectoryAppHandler that reads from and writes to in-memory buffers."""

    def __init__(self, method: str, path: str, body: bytes = b"", headers: dict = None):
        self.rfile = io.BytesIO(body)
        self.wfile = io.BytesIO()
        self.command = method
        self.path = path
        self.request_version = "HTTP/1.1"
        self.requestline = f"{method} {path} HTTP/1.1"
        self.directory = BASE_DIR
        self.headers = {
            "Content-Length": str(len(body)),
            "Content-Type": "application/json",
        }
        if headers:
            self.headers.update(headers)
        self.client_address = ("127.0.0.1", 54321)
        self.server = MockServer()
        self.close_connection = False
        self._reset_resp_headers_state()

    def handle_request(self):
        cmd = self.command.upper()
        if cmd == "GET":
            self.do_GET()
        elif cmd == "POST":
            self.do_POST()
        elif cmd == "HEAD":
            self.do_HEAD()
        elif cmd == "OPTIONS":
            self.do_OPTIONS()

    def get_response(self):
        self.wfile.seek(0)
        raw = self.wfile.read()
        parts = raw.split(b"\r\n\r\n", 1)
        headers_raw = parts[0].decode("utf-8", errors="replace")
        body_raw = parts[1] if len(parts) > 1 else b""
        status_line = headers_raw.splitlines()[0]
        status_code = int(status_line.split(" ")[1])
        try:
            body_json = json.loads(body_raw.decode("utf-8"))
        except Exception:
            body_json = body_raw.decode("utf-8", errors="replace")
        return status_code, body_json


class TestAPIInMemory(unittest.TestCase):
    ADMIN_KEY = "test_admin_passkey_m3_api"

    @classmethod
    def setUpClass(cls):
        cls._tmp_dir = tempfile.TemporaryDirectory()
        cls.temp_db_path = os.path.join(cls._tmp_dir.name, "test_api.db")
        cls.temp_upload_dir = os.path.join(cls._tmp_dir.name, "uploads")
        cls.temp_email_log = os.path.join(cls._tmp_dir.name, "email_log.txt")
        os.makedirs(cls.temp_upload_dir, exist_ok=True)

        cls._patches = [
            patch.object(db_mod, "DB_PATH", cls.temp_db_path),
            patch.object(config, "DB_PATH", cls.temp_db_path),
            patch.object(val_mod, "UPLOAD_DIR", cls.temp_upload_dir),
            patch.object(email_mod, "LOG_PATH", cls.temp_email_log),
            patch.object(db_mod, "is_supabase_enabled", return_value=False),
            patch.object(config, "ADMIN_PASSKEY", cls.ADMIN_KEY),
            patch.object(config, "FLW_PUBLIC_KEY", "FLWPUBK_TEST-907fc3ea1f385d5b0a3bd1c0d725a40d-X"),
            patch.object(config, "FLW_SECRET_HASH", "test_flw_secret_hash"),
            patch.dict(os.environ, {"LAGOS_TEST_MODE": "1", "LOG_PATH": cls.temp_email_log}),
        ]
        for p in cls._patches:
            p.start()

        limiter.clear()
        admin_limiter.clear()
        init_db()

    @classmethod
    def tearDownClass(cls):
        limiter.clear()
        admin_limiter.clear()
        for p in reversed(cls._patches):
            p.stop()
        cls._tmp_dir.cleanup()

    def setUp(self):
        limiter.clear()
        admin_limiter.clear()

    def _admin_headers(self, extra: dict = None) -> dict:
        hdrs = {"X-Admin-Key": self.ADMIN_KEY}
        if extra:
            hdrs.update(extra)
        return hdrs

    def test_health_check(self):
        h = InMemHandler("GET", "/api/health")
        h.handle_request()
        status, data = h.get_response()
        self.assertEqual(status, 200)
        self.assertEqual(data["status"], "ok")

    def test_get_listings_api(self):
        h = InMemHandler("GET", "/api/listings")
        h.handle_request()
        status, data = h.get_response()
        self.assertEqual(status, 200)
        self.assertTrue(data["success"])
        self.assertGreaterEqual(data["count"], 20)

    def test_get_listings_with_category_filter(self):
        h = InMemHandler("GET", "/api/listings?category=hotel")
        h.handle_request()
        status, data = h.get_response()
        self.assertEqual(status, 200)
        for item in data["listings"]:
            self.assertEqual(item["category"], "hotel")

    def create_test_vendor(self, email=None, rc="RC 1849201"):
        if not email:
            email = f"vendor_{uuid.uuid4().hex[:6]}@lagos.ng"
        reg_payload = {
            "business_name": "Test Verified Vendor Ltd",
            "rc_number": rc,
            "email": email,
            "whatsapp": "08031234567",
            "password": "testpassword123",
        }
        h = InMemHandler("POST", "/api/vendor/register", body=json.dumps(reg_payload).encode("utf-8"))
        h.handle_request()
        _, data = h.get_response()
        return data.get("token"), email, rc

    def test_submission_requires_vendor_auth(self):
        payload = {
            "business_name": "Unauthenticated Bistro",
            "rc_number": "RC 123456",
            "category": "restaurant",
            "area": "Ikoyi",
            "description": "Valid description length.",
            "price_range": "₦25,000",
            "whatsapp": "08012345678",
            "contact_name": "Tester",
            "contact_email": "tester@example.com",
        }
        h = InMemHandler("POST", "/api/submissions", body=json.dumps(payload).encode("utf-8"), headers={"Authorization": ""})
        h.handle_request()
        status, data = h.get_response()
        self.assertEqual(status, 401)
        self.assertIn("Vendor account required", data.get("error", ""))

    def test_submit_valid_listing_application(self):
        token, email, rc = self.create_test_vendor()
        payload = {
            "business_name": "In-Memory Test Villa",
            "rc_number": rc,
            "category": "apartment",
            "area": "Ikoyi",
            "description": "Stunning private villa in the heart of Ikoyi.",
            "price_range": "₦300,000 / night",
            "whatsapp": "08033334444",
            "instagram": "@ikoyivilla",
            "plan_tier": "featured",
            "contact_name": "Madam Kemi",
            "contact_email": email,
        }
        body = json.dumps(payload).encode("utf-8")
        h = InMemHandler("POST", "/api/submissions", body=body, headers={"Authorization": f"Bearer {token}"})
        h.handle_request()
        status, data = h.get_response()
        self.assertIn(status, [200, 201])
        self.assertTrue(data["success"])
        self.assertTrue(bool(data.get("submission_id")))

    def test_submit_invalid_payload_returns_422(self):
        token, _, _ = self.create_test_vendor()
        payload = {
            "business_name": "",
            "category": "invalid-cat",
            "area": "Ikoyi",
        }
        body = json.dumps(payload).encode("utf-8")
        h = InMemHandler("POST", "/api/submissions", body=body, headers={"Authorization": f"Bearer {token}"})
        h.handle_request()
        status, data = h.get_response()
        self.assertEqual(status, 422)
        self.assertIn("error", data)

    def test_admin_approve_and_reject_flow(self):
        token, email, rc = self.create_test_vendor()
        payload = {
            "business_name": "Admin Test Bistro",
            "rc_number": rc,
            "category": "restaurant",
            "area": "Victoria Island",
            "description": "Exquisite dining experience for admin testing.",
            "price_range": "₦25,000 avg spend",
            "whatsapp": "08099887766",
            "contact_name": "Bistro Owner",
            "contact_email": email,
            "plan_tier": "verified",
        }
        body = json.dumps(payload).encode("utf-8")
        h = InMemHandler("POST", "/api/submissions", body=body, headers={"Authorization": f"Bearer {token}"})
        h.handle_request()
        _, data = h.get_response()
        sub_id = data["submission_id"]

        db_mod.record_payment({
            "tx_ref": f"ref_adm_{uuid.uuid4().hex[:6]}",
            "transaction_id": f"tx_adm_{uuid.uuid4().hex[:6]}",
            "payment_type": "submission",
            "target_id": sub_id,
            "amount": 30000.0,
            "status": "successful",
        })

        h_approve = InMemHandler(
            "POST",
            f"/api/admin/submissions/{sub_id}/approve?featured=1",
            headers=self._admin_headers(),
        )
        h_approve.handle_request()
        status, approve_data = h_approve.get_response()
        self.assertEqual(status, 200)
        self.assertTrue(approve_data["success"])
        self.assertTrue(approve_data["promoted"])
        self.assertTrue(bool(approve_data["listing_id"]))

        h_list = InMemHandler("GET", "/api/listings?category=restaurant")
        h_list.handle_request()
        _, list_data = h_list.get_response()
        live_ids = [item["id"] for item in list_data["listings"]]
        self.assertIn(approve_data["listing_id"], live_ids)

    def test_admin_metrics_api(self):
        h = InMemHandler("GET", "/api/admin/metrics", headers=self._admin_headers())
        h.handle_request()
        status, data = h.get_response()
        self.assertEqual(status, 200)
        self.assertTrue(data["success"])
        self.assertIn("listings_today", data)
        self.assertIn("featured_spots", data)
        self.assertIn("total_pending", data)
        self.assertIn("submissions_today", data)

    def test_vendor_auth_and_dashboard_flow(self):
        test_email = f"vendor_{uuid.uuid4().hex[:6]}@lekki.ng"
        vendor_payload = {
            "business_name": "Lekki Luxury Suites",
            "email": test_email,
            "whatsapp": "08012349988",
            "password": "secure_vendor_pwd",
        }
        body = json.dumps(vendor_payload).encode("utf-8")
        h_reg = InMemHandler("POST", "/api/vendor/register", body=body)
        h_reg.handle_request()
        status, reg_data = h_reg.get_response()
        self.assertEqual(status, 201)
        self.assertTrue(reg_data["success"])
        self.assertTrue(bool(reg_data.get("token")))
        token = reg_data["token"]

        login_payload = {"email": test_email, "password": "secure_vendor_pwd"}
        h_login = InMemHandler("POST", "/api/vendor/login", body=json.dumps(login_payload).encode("utf-8"))
        h_login.handle_request()
        status, login_data = h_login.get_response()
        self.assertEqual(status, 200)
        self.assertEqual(login_data["vendor"]["email"], test_email)

        sub_payload = {
            "business_name": "Lekki Luxury Suites",
            "rc_number": "RC 888999",
            "category": "apartment",
            "area": "Lekki Phase 1",
            "description": "Original description before vendor edit.",
            "price_range": "₦200,000 / night",
            "whatsapp": "08012349988",
            "contact_name": "Vendor Manager",
            "contact_email": test_email,
        }
        h_sub = InMemHandler(
            "POST",
            "/api/submissions",
            body=json.dumps(sub_payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {token}"},
        )
        h_sub.handle_request()
        _, sub_data = h_sub.get_response()
        sub_id = sub_data["submission_id"]

        h_app = InMemHandler("POST", f"/api/admin/submissions/{sub_id}/approve", headers=self._admin_headers())
        h_app.handle_request()
        _, app_data = h_app.get_response()
        listing_id = app_data["listing_id"]

        h_my_listings = InMemHandler("GET", "/api/vendor/listings", headers={"Authorization": f"Bearer {token}"})
        h_my_listings.handle_request()
        status, my_data = h_my_listings.get_response()
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(my_data["listings"]), 1)
        self.assertEqual(my_data["listings"][0]["id"], listing_id)

        edit_payload = {
            "description": "Updated luxury suite with private rooftop pool.",
            "price_range": "₦250,000 / night",
        }
        h_edit = InMemHandler(
            "POST",
            f"/api/vendor/listings/{listing_id}/request-edit",
            body=json.dumps(edit_payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {token}"},
        )
        h_edit.handle_request()
        status, edit_data = h_edit.get_response()
        self.assertEqual(status, 200)
        self.assertTrue(edit_data["success"])
        req_id = edit_data["request_id"]

        h_admin_reqs = InMemHandler("GET", "/api/admin/requests", headers=self._admin_headers())
        h_admin_reqs.handle_request()
        status, reqs_data = h_admin_reqs.get_response()
        self.assertEqual(status, 200)
        req_ids = [r["id"] for r in reqs_data["requests"]]
        self.assertIn(req_id, req_ids)

        h_approve_req = InMemHandler("POST", f"/api/admin/requests/{req_id}/approve", headers=self._admin_headers())
        h_approve_req.handle_request()
        status, approve_req_data = h_approve_req.get_response()
        self.assertEqual(status, 200)
        self.assertTrue(approve_req_data["success"])

        h_pub = InMemHandler("GET", f"/api/listings/{listing_id}")
        h_pub.handle_request()
        status, pub_data = h_pub.get_response()
        self.assertEqual(status, 200)
        self.assertEqual(pub_data["listing"]["description"], "Updated luxury suite with private rooftop pool.")
        self.assertEqual(pub_data["listing"]["priceRange"], "₦250,000 / night")

    def test_payment_config_endpoint(self):
        h = InMemHandler("GET", "/api/payments/config")
        h.handle_request()
        status, data = h.get_response()
        self.assertEqual(status, 200)
        self.assertTrue(data["success"])
        self.assertEqual(data["currency"], "NGN")
        self.assertTrue(data["public_key"].startswith("FLWPUBK_TEST-"))
        self.assertIn("plans", data)
        self.assertIn("boosts", data)
        self.assertIn("renewal", data)

    def test_payment_verification_for_submission(self):
        token, email, rc = self.create_test_vendor()
        payload = {
            "business_name": "Flutterwave Test Beach Club",
            "rc_number": rc,
            "category": "lounge",
            "area": "Oniru",
            "description": "Premium oceanfront beach lounge with sunset views.",
            "price_range": "₦30,000 avg spend",
            "whatsapp": "08011223344",
            "plan_tier": "featured_1w",
            "contact_name": "Club Manager",
            "contact_email": email,
        }
        h_sub = InMemHandler(
            "POST",
            "/api/submissions",
            body=json.dumps(payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {token}"},
        )
        h_sub.handle_request()
        _, sub_data = h_sub.get_response()
        sub_id = sub_data["submission_id"]

        # Create authoritative payment intent
        h_int = InMemHandler(
            "POST",
            "/api/payments/intent",
            body=json.dumps({"payment_type": "submission", "target_id": sub_id}).encode("utf-8"),
            headers={"Authorization": f"Bearer {token}"},
        )
        h_int.handle_request()
        int_status, int_data = h_int.get_response()
        self.assertEqual(int_status, 200)
        self.assertEqual(int_data["amount"], 35000)

        tx_id = f"test_flw_{uuid.uuid4().hex[:8]}"
        verify_payload = {
            "transaction_id": tx_id,
            "tx_ref": int_data["tx_ref"],
            "payment_type": "submission",
            "target_id": sub_id,
            "customer": {"email": email, "name": "Club Manager", "phone": "08011223344"},
        }
        h_ver = InMemHandler(
            "POST",
            "/api/payments/verify",
            body=json.dumps(verify_payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {token}"},
        )
        h_ver.handle_request()
        status, ver_data = h_ver.get_response()
        self.assertEqual(status, 200)
        self.assertTrue(ver_data["success"])
        self.assertEqual(ver_data["amount"], 35000.0)

        # Idempotency: second submission of same tx_ref returns already_processed
        h_ver2 = InMemHandler(
            "POST",
            "/api/payments/verify",
            body=json.dumps(verify_payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {token}"},
        )
        h_ver2.handle_request()
        status2, ver_data2 = h_ver2.get_response()
        self.assertEqual(status2, 200)
        self.assertTrue(ver_data2["already_processed"])

    def test_payment_verification_for_boost(self):
        token, email, rc = self.create_test_vendor()
        payload = {
            "business_name": "Lagos Marina Yacht Club",
            "rc_number": rc,
            "category": "service",
            "area": "Victoria Island",
            "description": "Private yacht charters and boat cruises.",
            "price_range": "₦500,000 / day",
            "whatsapp": "08099001122",
            "contact_name": "Captain Dan",
            "contact_email": email,
        }
        h_sub = InMemHandler(
            "POST",
            "/api/submissions",
            body=json.dumps(payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {token}"},
        )
        h_sub.handle_request()
        _, sub_data = h_sub.get_response()
        sub_id = sub_data["submission_id"]

        h_app = InMemHandler("POST", f"/api/admin/submissions/{sub_id}/approve", headers=self._admin_headers())
        h_app.handle_request()
        _, app_data = h_app.get_response()
        listing_id = app_data["listing_id"]

        # Create authoritative intent for 1-Week Boost (₦35,000)
        h_int = InMemHandler(
            "POST",
            "/api/payments/intent",
            body=json.dumps({"payment_type": "boost", "target_id": listing_id, "duration": "1_week"}).encode("utf-8"),
            headers={"Authorization": f"Bearer {token}"},
        )
        h_int.handle_request()
        int_status, int_data = h_int.get_response()
        self.assertEqual(int_status, 200)
        self.assertEqual(int_data["amount"], 35000)

        tx_id = f"test_flw_{uuid.uuid4().hex[:8]}"
        boost_payload = {
            "transaction_id": tx_id,
            "tx_ref": int_data["tx_ref"],
            "payment_type": "boost",
            "target_id": listing_id,
            "metadata": {"duration": "1_week", "days": 7},
            "customer": {"email": email, "name": "Captain Dan", "phone": "08099001122"},
        }
        h_boost = InMemHandler(
            "POST",
            "/api/payments/verify",
            body=json.dumps(boost_payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {token}"},
        )
        h_boost.handle_request()
        status, boost_data = h_boost.get_response()
        self.assertEqual(status, 200)
        self.assertTrue(boost_data["success"])

        h_listing = InMemHandler("GET", f"/api/listings/{listing_id}")
        h_listing.handle_request()
        status, l_data = h_listing.get_response()
        self.assertEqual(status, 200)
        self.assertTrue(l_data["listing"]["featured"])
        self.assertTrue(bool(l_data["listing"]["featuredUntil"]))

    def test_admin_auth_rejection_without_passkey(self):
        h = InMemHandler("GET", "/api/admin/metrics", headers={"X-Admin-Key": "wrong_key"})
        h.handle_request()
        status, data = h.get_response()
        self.assertEqual(status, 401)
        self.assertIn("error", data)

    def test_vendor_submissions_endpoint(self):
        token, test_email, rc = self.create_test_vendor(rc="RC 333222")
        sub_payload = {
            "business_name": "Pending Verification Bistro",
            "rc_number": rc,
            "category": "restaurant",
            "area": "Ikeja",
            "description": "Fine dining awaiting approval.",
            "price_range": "₦20,000 avg",
            "whatsapp": "08011223344",
            "contact_name": "Chef Ngozi",
            "contact_email": test_email,
        }
        h_sub = InMemHandler(
            "POST",
            "/api/submissions",
            body=json.dumps(sub_payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {token}"},
        )
        h_sub.handle_request()

        h_subs = InMemHandler("GET", "/api/vendor/submissions", headers={"Authorization": f"Bearer {token}"})
        h_subs.handle_request()
        status, data = h_subs.get_response()
        self.assertEqual(status, 200)
        self.assertTrue(data["success"])
        self.assertGreaterEqual(len(data["submissions"]), 1)
        self.assertEqual(data["submissions"][0]["business_name"], "Pending Verification Bistro")

    def test_approve_submission_sets_owner_and_plan(self):
        token, test_email, rc = self.create_test_vendor(rc="RC 111000")
        sub_payload = {
            "business_name": "Yaba Tech Hub Lounge",
            "rc_number": rc,
            "category": "lounge",
            "area": "Yaba",
            "description": "Coworking lounge with artisanal coffee.",
            "price_range": "₦5,000",
            "whatsapp": "08055443322",
            "plan_tier": "featured_1w",
            "contact_name": "Founder Tunde",
            "contact_email": test_email,
        }
        h_sub = InMemHandler(
            "POST",
            "/api/submissions",
            body=json.dumps(sub_payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {token}"},
        )
        h_sub.handle_request()
        _, sub_data = h_sub.get_response()
        sub_id = sub_data["submission_id"]

        h_app = InMemHandler("POST", f"/api/admin/submissions/{sub_id}/approve", headers=self._admin_headers())
        h_app.handle_request()
        _, app_data = h_app.get_response()
        listing_id = app_data["listing_id"]

        h_my = InMemHandler("GET", "/api/vendor/listings", headers={"Authorization": f"Bearer {token}"})
        h_my.handle_request()
        status, my_data = h_my.get_response()
        self.assertEqual(status, 200)
        my_ids = [item["id"] for item in my_data["listings"]]
        self.assertIn(listing_id, my_ids)

    def test_post_acceptance_payment_and_live_activation_flow(self):
        """Tests Submit -> Admin Accepts & Sends Invoice -> Intent + Verify -> Auto-Published Live."""
        token, email, rc = self.create_test_vendor(rc="RC 444555")
        sub_payload = {
            "business_name": "Lekki Post-Acceptance Bistro",
            "rc_number": rc,
            "category": "restaurant",
            "area": "Lekki Phase 1",
            "description": "An upscale contemporary dining spot in Lekki.",
            "price_range": "₦15,000",
            "whatsapp": "08011223399",
            "contact_name": "Head Chef",
            "contact_email": email,
        }
        h_sub = InMemHandler(
            "POST",
            "/api/submissions",
            body=json.dumps(sub_payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {token}"},
        )
        h_sub.handle_request()
        status, sub_data = h_sub.get_response()
        self.assertEqual(status, 201)
        sub_id = sub_data["submission_id"]

        h_admin = InMemHandler("GET", "/api/admin/submissions", headers=self._admin_headers())
        h_admin.handle_request()
        status, admin_data = h_admin.get_response()
        self.assertEqual(status, 200)
        admin_sub_ids = [s["id"] for s in admin_data.get("submissions", [])]
        self.assertIn(sub_id, admin_sub_ids)

        h_accept = InMemHandler(
            "POST",
            f"/api/admin/submissions/{sub_id}/accept?featured=0",
            headers=self._admin_headers(),
        )
        h_accept.handle_request()
        status, accept_data = h_accept.get_response()
        self.assertEqual(status, 200)
        self.assertTrue(accept_data["success"])
        self.assertEqual(accept_data["status"], "accepted")
        self.assertEqual(accept_data["amount"], 30000)

        h_pub = InMemHandler("GET", f"/api/submissions/{sub_id}/public")
        h_pub.handle_request()
        status, pub_data = h_pub.get_response()
        self.assertEqual(status, 200)
        self.assertEqual(pub_data["submission"]["status"], "accepted")
        self.assertEqual(pub_data["submission"]["amount"], 30000)
        self.assertNotIn("contact_email", pub_data["submission"])

        h_int = InMemHandler(
            "POST",
            "/api/payments/intent",
            body=json.dumps({"payment_type": "submission", "target_id": sub_id}).encode("utf-8"),
            headers={"Authorization": f"Bearer {token}"},
        )
        h_int.handle_request()
        int_status, int_data = h_int.get_response()
        self.assertEqual(int_status, 200)
        tx_ref = int_data["tx_ref"]

        mock_flw_response = {
            "status": "success",
            "message": "Payment verified",
            "data": {
                "id": 998877,
                "tx_ref": tx_ref,
                "flw_ref": "FLW-MOCK-ACCEPT-1",
                "amount": 30000.0,
                "currency": "NGN",
                "status": "successful",
                "customer": {"email": email, "name": "Head Chef"},
            },
        }

        with patch("urllib.request.urlopen") as mock_url:
            mock_url.return_value.__enter__.return_value.read.return_value = json.dumps(mock_flw_response).encode("utf-8")
            h_verify = InMemHandler(
                "POST",
                "/api/payments/verify",
                body=json.dumps({
                    "transaction_id": "998877",
                    "tx_ref": tx_ref,
                    "payment_type": "submission",
                    "target_id": sub_id,
                    "expected_amount": 30000,
                }).encode("utf-8"),
                headers={"Authorization": f"Bearer {token}"},
            )
            h_verify.handle_request()
            status, v_res = h_verify.get_response()
            self.assertEqual(status, 200)
            self.assertTrue(v_res["success"])

        h_dir = InMemHandler("GET", "/api/listings?category=restaurant")
        h_dir.handle_request()
        status, dir_data = h_dir.get_response()
        self.assertEqual(status, 200)
        live_names = [item["name"] for item in dir_data.get("listings", [])]
        self.assertIn("Lekki Post-Acceptance Bistro", live_names)

    def test_rejection_surfaces_on_vendor_dashboard(self):
        token, email, rc = self.create_test_vendor(rc="RC 777888")
        sub_payload = {
            "business_name": "Rejected Startup Hub",
            "rc_number": rc,
            "category": "service",
            "area": "Yaba",
            "description": "An incubator needing verification.",
            "whatsapp": "08012345678",
            "contact_name": "Founder",
            "contact_email": email,
        }
        h_sub = InMemHandler(
            "POST",
            "/api/submissions",
            body=json.dumps(sub_payload).encode("utf-8"),
            headers={"Authorization": f"Bearer {token}"},
        )
        h_sub.handle_request()
        _, sub_data = h_sub.get_response()
        sub_id = sub_data["submission_id"]

        reject_reason = "CAC registration number does not match registered entity name."
        h_rej = InMemHandler(
            "POST",
            f"/api/admin/submissions/{sub_id}/reject",
            body=json.dumps({"reason": reject_reason}).encode("utf-8"),
            headers=self._admin_headers(),
        )
        h_rej.handle_request()
        status, rej_data = h_rej.get_response()
        self.assertEqual(status, 200)
        self.assertTrue(rej_data["success"])

        h_vsubs = InMemHandler("GET", "/api/vendor/submissions", headers={"Authorization": f"Bearer {token}"})
        h_vsubs.handle_request()
        status, vdata = h_vsubs.get_response()
        self.assertEqual(status, 200)
        target_sub = next((s for s in vdata["submissions"] if s["id"] == sub_id), None)
        self.assertIsNotNone(target_sub)
        self.assertEqual(target_sub["status"], "rejected")
        self.assertEqual(target_sub["notes"], reject_reason)


if __name__ == "__main__":
    unittest.main()
