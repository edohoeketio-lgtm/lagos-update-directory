"""
Unit and Integration tests for Supabase Google OAuth JWT authentication across auth-protected endpoints:
- /api/vendor/listings
- /api/vendor/me
- /api/vendor/submissions
- /api/submissions
- /api/reviews

Validates:
1. Endpoints succeed (200/201) when given a Supabase Google OAuth JWT via Authorization: Bearer <token>.
2. Succeed even when SUPABASE_KEY is unset ("") as in Vercel environment.
3. Succeed even when the user has no prior row in the vendors table.
4. Strictly reject legacy custom headers (X-Vendor-Token, X-Session-Token) and query-string tokens (401),
   with CORS preflight exposing Bearer Authorization + X-Admin-Key only.
"""
import base64
import io
import json
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from server import config, db as db_mod, email_service as email_mod, validators as val_mod
from server.app import DirectoryAppHandler, admin_limiter
from server.db import init_db
from server.rate_limiter import limiter


def create_simulated_supabase_jwt(sub: str, email: str, name: str = "Google User", exp_in_seconds: int = 3600) -> str:
    """Creates a standard simulated Supabase Auth JWT without external dependencies."""
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "iss": f"{config.SUPABASE_URL.rstrip('/')}/auth/v1",
        "sub": sub,
        "aud": "authenticated",
        "role": "authenticated",
        "email": email,
        "app_metadata": {
            "provider": "google",
            "providers": ["google"],
        },
        "user_metadata": {
            "full_name": name,
            "name": name,
            "email": email,
            "avatar_url": "https://lh3.googleusercontent.com/test_avatar",
        },
        "exp": int(time.time()) + exp_in_seconds,
        "iat": int(time.time()),
    }

    def b64url(data: dict) -> str:
        b = json.dumps(data, ensure_ascii=False).encode("utf-8")
        return base64.b64encode(b).decode("utf-8").replace("+", "-").replace("/", "_").rstrip("=")

    h_b64 = b64url(header)
    p_b64 = b64url(payload)
    sig_b64 = "simulated_signature_blob"
    return f"{h_b64}.{p_b64}.{sig_b64}"


class InMemRequestHandler(DirectoryAppHandler):
    """Subclass of DirectoryAppHandler for zero-socket in-memory testing."""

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
        self.server = None
        self.close_connection = False
        self._reset_resp_headers_state()

    def handle_request(self):
        if self.command == "GET":
            self.do_GET()
        elif self.command == "POST":
            self.do_POST()
        elif self.command == "OPTIONS":
            self.do_OPTIONS()

    def get_response(self):
        self.wfile.seek(0)
        raw = self.wfile.read()
        parts = raw.split(b"\r\n\r\n", 1)
        header_text = parts[0].decode("utf-8", errors="replace")
        status_line = header_text.splitlines()[0]
        status_code = int(status_line.split(" ")[1])
        body_json = {}
        if len(parts) > 1 and parts[1]:
            try:
                body_json = json.loads(parts[1].decode("utf-8"))
            except Exception:
                body_json = {"raw": parts[1].decode("utf-8", errors="replace")}
        return status_code, body_json, header_text


class TestSupabaseAuthEndpoints(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp_dir = tempfile.TemporaryDirectory()
        cls.temp_db_path = os.path.join(cls._tmp_dir.name, "supabase_auth_endpoints.db")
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

    @classmethod
    def tearDownClass(cls):
        limiter.clear()
        admin_limiter.clear()
        for p in reversed(cls._patches):
            p.stop()
        cls._tmp_dir.cleanup()

    def setUp(self):
        limiter.clear()
        self.test_sub = str(uuid.uuid4())
        self.test_email = f"google_user_{self.test_sub[:8]}@gmail.com"
        self.test_name = "Chief Google User"
        self.jwt_token = create_simulated_supabase_jwt(self.test_sub, self.test_email, self.test_name)

    def test_vendor_me_with_supabase_jwt_no_prior_vendor_row(self):
        handler = InMemRequestHandler("GET", "/api/vendor/me", headers={
            "Authorization": f"Bearer {self.jwt_token}",
        })
        handler.handle_request()
        status, body, _ = handler.get_response()

        self.assertEqual(status, 200, f"Expected 200, got {status}: {body}")
        self.assertTrue(body.get("success"))
        vendor = body.get("vendor", {})
        self.assertEqual(vendor.get("email"), self.test_email)
        self.assertEqual(vendor.get("business_name"), self.test_name)

    def test_vendor_listings_with_supabase_jwt_no_prior_vendor_row(self):
        handler = InMemRequestHandler("GET", "/api/vendor/listings", headers={
            "Authorization": f"Bearer {self.jwt_token}",
        })
        handler.handle_request()
        status, body, _ = handler.get_response()

        self.assertEqual(status, 200, f"Expected 200, got {status}: {body}")
        self.assertTrue(body.get("success"))
        self.assertIsInstance(body.get("listings"), list)

    def test_vendor_submissions_with_supabase_jwt_no_prior_vendor_row(self):
        handler = InMemRequestHandler("GET", "/api/vendor/submissions", headers={
            "Authorization": f"Bearer {self.jwt_token}",
        })
        handler.handle_request()
        status, body, _ = handler.get_response()

        self.assertEqual(status, 200, f"Expected 200, got {status}: {body}")
        self.assertTrue(body.get("success"))
        self.assertIsInstance(body.get("submissions"), list)

    def test_submissions_post_with_supabase_jwt_no_prior_vendor_row(self):
        payload = {
            "business_name": f"Google Vendor Business {self.test_sub[:6]}",
            "rc_number": "RC 8829104",
            "category": "restaurant",
            "area": "Victoria Island",
            "description": "Premium dining experience along Adeola Odeku.",
            "price_range": "₦25,000 - ₦60,000",
            "whatsapp": "08031234567",
            "contact_name": self.test_name,
            "contact_email": self.test_email,
            "plan_tier": "verified",
        }
        body_bytes = json.dumps(payload).encode("utf-8")
        handler = InMemRequestHandler("POST", "/api/submissions", body=body_bytes, headers={
            "Authorization": f"Bearer {self.jwt_token}",
        })
        handler.handle_request()
        status, body, _ = handler.get_response()

        self.assertEqual(status, 201, f"Expected 201, got {status}: {body}")
        self.assertTrue(body.get("success"))
        self.assertTrue(body.get("submission_id"))

    def test_reviews_post_with_supabase_jwt(self):
        payload = {
            "listing_id": "2",
            "star_rating": 5,
            "comment": "Exceptional hospitality, security, and dining in Victoria Island.",
        }
        body_bytes = json.dumps(payload).encode("utf-8")
        handler = InMemRequestHandler("POST", "/api/reviews", body=body_bytes, headers={
            "Authorization": f"Bearer {self.jwt_token}",
        })
        handler.handle_request()
        status, body, _ = handler.get_response()

        self.assertEqual(status, 201, f"Expected 201, got {status}: {body}")
        self.assertTrue(body.get("success"))
        review = body.get("review", {})
        self.assertEqual(review.get("listing_id"), "2")
        self.assertEqual(review.get("star_rating"), 5)

    def test_legacy_x_vendor_token_header_rejected(self):
        """Strictly Bearer-only: X-Vendor-Token header must return 401."""
        handler = InMemRequestHandler("GET", "/api/vendor/me", headers={
            "X-Vendor-Token": self.jwt_token,
        })
        handler.handle_request()
        status, _, _ = handler.get_response()
        self.assertEqual(status, 401)

    def test_legacy_x_session_token_header_rejected(self):
        """Strictly Bearer-only: X-Session-Token header must return 401."""
        handler = InMemRequestHandler("GET", "/api/vendor/me", headers={
            "X-Session-Token": self.jwt_token,
        })
        handler.handle_request()
        status, _, _ = handler.get_response()
        self.assertEqual(status, 401)

    def test_token_via_query_param_rejected(self):
        """Query-string tokens (?vendor_token=, ?session_token=, ?token=, ?access_token=) must return 401."""
        for param in ("vendor_token", "session_token", "token", "access_token"):
            handler = InMemRequestHandler("GET", f"/api/vendor/me?{param}={self.jwt_token}")
            handler.handle_request()
            status, _, _ = handler.get_response()
            self.assertEqual(status, 401, f"?{param}= should be rejected with 401")

    def test_cors_options_preflight_allows_bearer_only(self):
        """OPTIONS preflight returns 204 and allows Authorization + X-Admin-Key (no legacy custom token headers)."""
        handler = InMemRequestHandler("OPTIONS", "/api/vendor/me")
        handler.handle_request()
        status, _, header_text = handler.get_response()
        self.assertEqual(status, 204)
        self.assertIn("Authorization", header_text)
        self.assertIn("X-Admin-Key", header_text)
        self.assertNotIn("X-Session-Token", header_text)
        self.assertNotIn("X-Vendor-Token", header_text)


if __name__ == "__main__":
    unittest.main()
