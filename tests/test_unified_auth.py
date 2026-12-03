"""
Unit & Integration Tests for Unified Firebase Auth & Progressive Profiling.
Fully hermetic with temp DB_PATH, UPLOAD_DIR, ephemeral port, and isolated env patches.
"""
import http.server
import json
import os
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.request
import uuid

from server import config, db as db_mod, email_service as email_mod, validators as val_mod
from server.app import DirectoryAppHandler, admin_limiter
from server.rate_limiter import limiter


class _QuietThreadingHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class TestUnifiedAuth(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp_dir = tempfile.TemporaryDirectory()
        cls.temp_db_path = os.path.join(cls._tmp_dir.name, "unified_auth.db")
        cls.temp_upload_dir = os.path.join(cls._tmp_dir.name, "uploads")
        cls.temp_email_log = os.path.join(cls._tmp_dir.name, "email_log.txt")
        os.makedirs(cls.temp_upload_dir, exist_ok=True)

        cls._patches = [
            patch.object(db_mod, "DB_PATH", cls.temp_db_path),
            patch.object(config, "DB_PATH", cls.temp_db_path),
            patch.object(val_mod, "UPLOAD_DIR", cls.temp_upload_dir),
            patch.object(email_mod, "LOG_PATH", cls.temp_email_log),
            patch.object(db_mod, "is_supabase_enabled", return_value=False),
            patch.object(config, "FIREBASE_PROJECT_ID", "test-lagos-project"),
            patch.dict(os.environ, {"LAGOS_TEST_MODE": "1", "FIREBASE_PROJECT_ID": "test-lagos-project", "LOG_PATH": cls.temp_email_log}),
        ]
        for p in cls._patches:
            p.start()

        limiter.clear()
        admin_limiter.clear()
        db_mod.init_db()

        cls.httpd = _QuietThreadingHTTPServer(("127.0.0.1", 0), DirectoryAppHandler)
        cls.port = cls.httpd.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.server_thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.server_thread.start()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.httpd.shutdown()
            cls.httpd.server_close()
            cls.server_thread.join(timeout=5.0)
        except Exception:
            pass
        limiter.clear()
        admin_limiter.clear()
        for p in reversed(cls._patches):
            p.stop()
        cls._tmp_dir.cleanup()

    def setUp(self):
        limiter.clear()

    def test_01_auth_config(self):
        req = urllib.request.Request(f"{self.base_url}/api/auth/config")
        with urllib.request.urlopen(req, timeout=5) as res:
            self.assertEqual(res.status, 200)
            data = json.loads(res.read().decode())
            self.assertTrue(data.get("success"))
            self.assertTrue(bool(data.get("projectId")))

    def test_02_firebase_token_verify_and_user_creation(self):
        test_uid = f"fb_user_{uuid.uuid4().hex[:8]}"
        test_email = f"{test_uid}@example.com"
        mock_token = f"mock_token_{test_uid}:{test_email}:Adebayo Johnson"

        payload = json.dumps({"id_token": mock_token}).encode()
        req = urllib.request.Request(
            f"{self.base_url}/api/auth/verify",
            data=payload,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=5) as res:
            self.assertEqual(res.status, 200)
            data = json.loads(res.read().decode())
            self.assertTrue(data.get("success"))
            self.assertIn("session_token", data)
            user = data.get("user", {})
            self.assertEqual(user.get("email"), test_email)
            self.assertEqual(user.get("display_name"), "Adebayo Johnson")
            self.assertFalse(user.get("has_vendor_profile"))

    def test_03_progressive_vendor_profile(self):
        test_uid = f"fb_vendor_{uuid.uuid4().hex[:8]}"
        test_email = f"{test_uid}@example.com"
        mock_token = f"mock_token_{test_uid}:{test_email}:Folake Martins"

        payload = json.dumps({"id_token": mock_token}).encode()
        req = urllib.request.Request(
            f"{self.base_url}/api/auth/verify",
            data=payload,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=5) as res:
            auth_data = json.loads(res.read().decode())
            session_token = auth_data["session_token"]

        profile_payload = json.dumps({
            "business_name": "Folake Gourmet Catering Ltd",
            "cac_number": "RC 8829104",
            "whatsapp": "08031234567",
        }).encode()

        req_profile = urllib.request.Request(
            f"{self.base_url}/api/vendor/profile",
            data=profile_payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {session_token}",
            },
        )
        with urllib.request.urlopen(req_profile, timeout=5) as res:
            self.assertEqual(res.status, 200)
            data = json.loads(res.read().decode())
            self.assertTrue(data.get("success"))
            vp = data.get("vendor_profile", {})
            self.assertEqual(vp.get("business_name"), "Folake Gourmet Catering Ltd")
            self.assertEqual(vp.get("cac_number"), "RC 8829104")

        req_me = urllib.request.Request(
            f"{self.base_url}/api/auth/me",
            headers={"Authorization": f"Bearer {session_token}"},
        )
        with urllib.request.urlopen(req_me, timeout=5) as res:
            self.assertEqual(res.status, 200)
            data = json.loads(res.read().decode())
            self.assertTrue(data.get("user", {}).get("has_vendor_profile"))

    def test_04_submission_with_unified_profile(self):
        limiter.clear()
        test_uid = f"fb_lister_{uuid.uuid4().hex[:8]}"
        test_email = f"{test_uid}@example.com"
        mock_token = f"mock_token_{test_uid}:{test_email}:Tariq Alabi"

        payload = json.dumps({"id_token": mock_token}).encode()
        req = urllib.request.Request(
            f"{self.base_url}/api/auth/verify",
            data=payload,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=5) as res:
            session_token = json.loads(res.read().decode())["session_token"]

        req_profile = urllib.request.Request(
            f"{self.base_url}/api/vendor/profile",
            data=json.dumps({
                "business_name": "Eko Prime Executive Suites",
                "cac_number": "BN 9931023",
                "whatsapp": "08098765432",
            }).encode(),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {session_token}",
            },
        )
        with urllib.request.urlopen(req_profile, timeout=5) as res:
            self.assertEqual(res.status, 200)

        sub_payload = json.dumps({
            "business_name": "Eko Prime Executive Suites",
            "rc_number": "BN 9931023",
            "category": "apartment",
            "area": "Victoria Island",
            "description": "Premium 2-bedroom serviced apartments on Victoria Island with waterfront views and 24/7 security.",
            "price_range": "₦120,000 / night",
            "whatsapp": "08098765432",
            "instagram": "@ekoprime",
            "plan_tier": "verified",
            "contact_name": "Tariq Alabi",
            "contact_email": test_email,
        }).encode()

        req_sub = urllib.request.Request(
            f"{self.base_url}/api/submissions",
            data=sub_payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {session_token}",
            },
        )
        with urllib.request.urlopen(req_sub, timeout=5) as res:
            self.assertIn(res.status, [200, 201])
            data = json.loads(res.read().decode())
            self.assertTrue(data.get("success"))


if __name__ == "__main__":
    unittest.main()
