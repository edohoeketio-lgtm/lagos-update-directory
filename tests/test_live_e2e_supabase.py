"""
End-to-end verification of Supabase Google OAuth JWT against a live HTTP socket.
Simulates a Google OAuth JWT hitting:
1. GET /api/vendor/listings
2. GET /api/vendor/me
3. GET /api/vendor/submissions
4. POST /api/submissions
5. POST /api/reviews
Validates that with SUPABASE_KEY="" (Vercel env) and zero prior vendor rows, all return 200/201.
Fully isolated with temp DB_PATH, UPLOAD_DIR, and ephemeral port 0.
"""
import base64
import http.server
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.request
import uuid
import time

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import server.config as config
from server import db as db_mod, email_service as email_mod, validators as val_mod
from server.app import DirectoryAppHandler, admin_limiter
from server.db import get_connection, init_db
from server.rate_limiter import limiter


class _QuietThreadingHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class TestLiveE2ESupabase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp_dir = tempfile.TemporaryDirectory()
        cls.temp_db_path = os.path.join(cls._tmp_dir.name, "live_e2e_supabase.db")
        cls.temp_upload_dir = os.path.join(cls._tmp_dir.name, "uploads")
        cls.temp_email_log = os.path.join(cls._tmp_dir.name, "email_log.txt")
        os.makedirs(cls.temp_upload_dir, exist_ok=True)

        cls._patches = [
            patch.object(db_mod, "DB_PATH", cls.temp_db_path),
            patch.object(config, "DB_PATH", cls.temp_db_path),
            patch.object(val_mod, "UPLOAD_DIR", cls.temp_upload_dir),
            patch.object(email_mod, "LOG_PATH", cls.temp_email_log),
            patch.object(db_mod, "is_supabase_enabled", return_value=False),
            patch.object(config, "SUPABASE_KEY", ""),
            patch.dict(os.environ, {"LAGOS_TEST_MODE": "1", "LOG_PATH": cls.temp_email_log}),
        ]
        for p in cls._patches:
            p.start()

        limiter.clear()
        admin_limiter.clear()
        init_db()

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
        self.sub = str(uuid.uuid4())
        self.email = f"live_e2e_{self.sub[:8]}@lagos.ng"
        self.name = "Engr. Babatunde Adeleke"

        conn = get_connection()
        try:
            c = conn.cursor()
            c.execute("SELECT * FROM vendors WHERE email = ?", (self.email,))
            self.assertIsNone(c.fetchone(), "Vendor must not exist before test")
        finally:
            conn.close()

        header = {"alg": "HS256", "typ": "JWT"}
        payload = {
            "iss": f"{config.SUPABASE_URL.rstrip('/')}/auth/v1",
            "sub": self.sub,
            "aud": "authenticated",
            "role": "authenticated",
            "email": self.email,
            "app_metadata": {"provider": "google", "providers": ["google"]},
            "user_metadata": {
                "full_name": self.name,
                "name": self.name,
                "email": self.email,
                "avatar_url": "https://lh3.googleusercontent.com/avatar",
            },
            "exp": int(time.time()) + 3600,
            "iat": int(time.time()),
        }

        def b64url(d):
            return base64.b64encode(json.dumps(d).encode("utf-8")).decode("utf-8").replace("+", "-").replace("/", "_").rstrip("=")

        self.jwt_token = f"{b64url(header)}.{b64url(payload)}.signature_blob"

    def test_01_get_vendor_listings_live(self):
        req = urllib.request.Request(
            f"{self.base_url}/api/vendor/listings",
            headers={"Authorization": f"Bearer {self.jwt_token}"},
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertEqual(r.status, 200)
            data = json.loads(r.read().decode())
            self.assertTrue(data.get("success"))
            self.assertEqual(data.get("listings"), [])

    def test_02_get_vendor_me_live(self):
        req = urllib.request.Request(
            f"{self.base_url}/api/vendor/me",
            headers={"Authorization": f"Bearer {self.jwt_token}"},
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertEqual(r.status, 200)
            data = json.loads(r.read().decode())
            self.assertTrue(data.get("success"))
            vendor = data.get("vendor", {})
            self.assertEqual(vendor.get("email"), self.email)
            self.assertEqual(vendor.get("business_name"), self.name)

    def test_03_get_vendor_submissions_live(self):
        req = urllib.request.Request(
            f"{self.base_url}/api/vendor/submissions",
            headers={"Authorization": f"Bearer {self.jwt_token}"},
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertEqual(r.status, 200)
            data = json.loads(r.read().decode())
            self.assertTrue(data.get("success"))
            self.assertEqual(data.get("submissions"), [])

    def test_04_post_submissions_live(self):
        payload = {
            "business_name": f"Adeleke Marine Charters {self.sub[:6]}",
            "rc_number": "RC 8829104",
            "category": "service",
            "area": "Victoria Island",
            "description": "Luxury private boat charters from VI to Ilashe beach.",
            "price_range": "₦350,000 / day",
            "whatsapp": "08031234567",
            "contact_name": self.name,
            "contact_email": self.email,
            "plan_tier": "verified",
        }
        req = urllib.request.Request(
            f"{self.base_url}/api/submissions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.jwt_token}",
            },
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertEqual(r.status, 201)
            data = json.loads(r.read().decode())
            self.assertTrue(data.get("success"))
            self.assertTrue(bool(data.get("submission_id")))

    def test_05_post_reviews_live(self):
        payload = {
            "listing_id": "2",
            "star_rating": 5,
            "comment": "Outstanding Sunday brunch and attentive staff at Eko Hotel!",
        }
        req = urllib.request.Request(
            f"{self.base_url}/api/reviews",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.jwt_token}",
            },
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            self.assertEqual(r.status, 201)
            data = json.loads(r.read().decode())
            self.assertTrue(data.get("success"))
            rev = data.get("review", {})
            self.assertEqual(rev.get("listing_id"), "2")
            self.assertEqual(rev.get("star_rating"), 5)
            self.assertEqual(rev.get("status"), "pending")


if __name__ == "__main__":
    unittest.main()
