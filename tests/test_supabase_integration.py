"""
Tests for Supabase Cloud Database & Storage Integration.
Verifies payload preparation, fallback mechanisms, and Supabase client safety.
"""
import unittest
import os
import sys
import json
import time
import base64
from unittest.mock import patch, MagicMock

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import server.config as config
from server.supabase_db import (
    is_supabase_enabled,
    supabase_upsert,
    supabase_insert,
    supabase_sync_listing,
    supabase_sync_submission,
    supabase_sync_review,
    supabase_update_review_status,
    supabase_get_public_reviews,
    supabase_get_listings,
    verify_supabase_token,
)
from server.validators import upload_to_supabase_storage, process_uploaded_photos


def _make_fake_resp(payload):
    resp = MagicMock()
    resp.status = 200
    resp.read.return_value = json.dumps(payload).encode("utf-8")
    resp.__enter__ = MagicMock(return_value=resp)
    resp.__exit__ = MagicMock(return_value=False)
    return resp


def _make_jwt(payload: dict) -> str:
    def b64(d):
        raw = json.dumps(d).encode("utf-8")
        return base64.b64encode(raw).decode("utf-8").replace("+", "-").replace("/", "_").rstrip("=")
    return f"{b64({'alg': 'HS256', 'typ': 'JWT'})}.{b64(payload)}.sig"


class TestSupabaseIntegration(unittest.TestCase):
    def setUp(self):
        self.orig_test_mode = os.environ.get("LAGOS_TEST_MODE")
        self.orig_url = config.SUPABASE_URL
        self.orig_key = config.SUPABASE_KEY
        os.environ["LAGOS_TEST_MODE"] = "1"

    def tearDown(self):
        if self.orig_test_mode is None:
            os.environ.pop("LAGOS_TEST_MODE", None)
        else:
            os.environ["LAGOS_TEST_MODE"] = self.orig_test_mode
        config.SUPABASE_URL = self.orig_url
        config.SUPABASE_KEY = self.orig_key

    def test_supabase_disabled_in_test_mode(self):
        """Ensures tests do not hit production Supabase when LAGOS_TEST_MODE is active."""
        self.assertFalse(is_supabase_enabled())
        self.assertIsNone(upload_to_supabase_storage(b"test", "test.jpg"))

    def test_local_storage_fallback_in_test_mode(self):
        """Ensures photo processing falls back cleanly to local uploads when Supabase is disabled."""
        dummy_base64_jpeg = "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP//////////////////////////////////////////////////////////////////////////////////////wgALCAABAAEBAREA/8QAFBABAAAAAAAAAAAAAAAAAAAAAP/aAAgBAQABPxA="
        paths = process_uploaded_photos([dummy_base64_jpeg], "sub-test-123")
        self.assertEqual(len(paths), 1)
        self.assertTrue(paths[0].startswith("/uploads/vendor_subtest1_1.jpg"))

    def test_upserts_use_merge_duplicates_and_on_conflict(self):
        """POST syncs and generic supabase_upsert send Prefer: resolution=merge-duplicates,return=representation."""
        config.SUPABASE_URL = "https://example.supabase.co"
        config.SUPABASE_KEY = "test-service-key"
        with patch.dict(os.environ, {"LAGOS_TEST_MODE": "0"}):
            with patch("urllib.request.urlopen", return_value=_make_fake_resp([{"id": "1"}])) as mock_open:
                self.assertTrue(supabase_sync_listing({"id": "1", "name": "Test"}))
                req = mock_open.call_args[0][0]
                self.assertEqual(req.get_method(), "POST")
                self.assertIn("/rest/v1/listings?on_conflict=id", req.full_url)
                self.assertEqual(
                    req.get_header("Prefer"),
                    "resolution=merge-duplicates,return=representation",
                )

            with patch("urllib.request.urlopen", return_value=_make_fake_resp([{"id": "sub1"}])) as mock_open:
                self.assertTrue(supabase_sync_submission({"id": "sub1"}))
                req = mock_open.call_args[0][0]
                self.assertIn("/rest/v1/submissions?on_conflict=id", req.full_url)
                self.assertEqual(
                    req.get_header("Prefer"),
                    "resolution=merge-duplicates,return=representation",
                )

            with patch("urllib.request.urlopen", return_value=_make_fake_resp([{"id": "rev1"}])) as mock_open:
                self.assertTrue(supabase_sync_review({"id": "rev1"}))
                req = mock_open.call_args[0][0]
                self.assertIn("/rest/v1/reviews?on_conflict=id", req.full_url)
                self.assertEqual(
                    req.get_header("Prefer"),
                    "resolution=merge-duplicates,return=representation",
                )

            with patch("urllib.request.urlopen", return_value=_make_fake_resp([{"email": "a@b.com"}])) as mock_open:
                self.assertTrue(supabase_upsert("vendors", {"email": "a@b.com"}, on_conflict="email"))
                req = mock_open.call_args[0][0]
                self.assertIn("/rest/v1/vendors?on_conflict=email", req.full_url)
                self.assertEqual(
                    req.get_header("Prefer"),
                    "resolution=merge-duplicates,return=representation",
                )

            with patch("urllib.request.urlopen", return_value=_make_fake_resp([{"id": "p1"}])) as mock_open:
                self.assertTrue(supabase_insert("payments", {"id": "p1"}))
                req = mock_open.call_args[0][0]
                self.assertEqual(req.get_method(), "POST")
                self.assertEqual(req.get_header("Prefer"), "return=representation")

    def test_get_listings_uses_is_active_int_ordering_and_escaped_filters(self):
        """supabase_get_listings queries is_active=eq.1, promoted.desc,created_at.desc, and escapes filters with safe=''."""
        config.SUPABASE_URL = "https://example.supabase.co"
        config.SUPABASE_KEY = "test-service-key"
        with patch.dict(os.environ, {"LAGOS_TEST_MODE": "0"}):
            with patch("urllib.request.urlopen", return_value=_make_fake_resp([])) as mock_open:
                res = supabase_get_listings(category="food&drink/bar=1", area="VI/Ikoyi&Lekki")
                self.assertEqual(res, [])
                req = mock_open.call_args[0][0]
                self.assertIn("is_active=eq.1", req.full_url)
                self.assertNotIn("status=eq.active", req.full_url)
                self.assertNotIn("is_active=eq.true", req.full_url)
                self.assertIn("order=promoted.desc,created_at.desc", req.full_url)
                self.assertIn("category=eq.food%26drink%2Fbar%3D1", req.full_url)
                self.assertIn("area=eq.VI%2FIkoyi%26Lekki", req.full_url)

    def test_review_filters_escape_ids(self):
        """supabase_update_review_status and supabase_get_public_reviews escape IDs with safe=''."""
        config.SUPABASE_URL = "https://example.supabase.co"
        config.SUPABASE_KEY = "test-service-key"
        with patch.dict(os.environ, {"LAGOS_TEST_MODE": "0"}):
            with patch("urllib.request.urlopen", return_value=_make_fake_resp([])) as mock_open:
                self.assertTrue(supabase_update_review_status("rev&status=approved/1", "approved"))
                req = mock_open.call_args[0][0]
                self.assertIn("id=eq.rev%26status%3Dapproved%2F1", req.full_url)
                self.assertEqual(req.get_header("Prefer"), "return=representation")

            with patch("urllib.request.urlopen", return_value=_make_fake_resp([])) as mock_open:
                res = supabase_get_public_reviews("list&eq=1/2")
                self.assertEqual(res, [])
                req = mock_open.call_args[0][0]
                self.assertIn("listing_id=eq.list%26eq%3D1%2F2", req.full_url)

    def test_verify_supabase_token_fail_closed_in_production(self):
        """Rejects mock tokens & unsigned JWTs in production, and rejects unsigned JWTs when SUPABASE_KEY is set."""
        jwt = _make_jwt({
            "iss": f"{config.SUPABASE_URL.rstrip('/')}/auth/v1",
            "sub": "u-123",
            "aud": "authenticated",
            "role": "authenticated",
            "email": "user@example.com",
            "exp": int(time.time()) + 3600,
        })

        # Production mode (LAGOS_TEST_MODE=0) with empty SUPABASE_KEY -> must reject both mock and unsigned JWT
        config.SUPABASE_KEY = ""
        with patch.dict(os.environ, {"LAGOS_TEST_MODE": "0"}):
            self.assertIsNone(verify_supabase_token("mock_supabase_123:a@b.com:Test"))
            self.assertIsNone(verify_supabase_token("mock_token_123:a@b.com:Test"))
            self.assertIsNone(verify_supabase_token(jwt))

        # Test mode with non-empty SUPABASE_KEY -> must NOT fall back to unsigned JWT
        config.SUPABASE_KEY = "non-empty-key"
        with patch.dict(os.environ, {"LAGOS_TEST_MODE": "1"}):
            with patch("urllib.request.urlopen", side_effect=RuntimeError("network down")):
                self.assertIsNone(verify_supabase_token(jwt))

        # Test mode with empty SUPABASE_KEY -> unsigned JWT works for valid payload, rejects expired
        config.SUPABASE_KEY = ""
        with patch.dict(os.environ, {"LAGOS_TEST_MODE": "1"}):
            decoded = verify_supabase_token(jwt)
            self.assertIsNotNone(decoded)
            self.assertEqual(decoded["uid"], "u-123")
            expired_jwt = _make_jwt({
                "iss": f"{config.SUPABASE_URL.rstrip('/')}/auth/v1",
                "sub": "u-123",
                "aud": "authenticated",
                "email": "user@example.com",
                "exp": int(time.time()) - 120,
            })
            self.assertIsNone(verify_supabase_token(expired_jwt))


if __name__ == "__main__":
    unittest.main()
