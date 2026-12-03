"""
Comprehensive Milestone 3 (Items 13-17) HTTP API, Security Hardening & Deployment Adapter Tests.
Hermetic: isolates DB_PATH, UPLOAD_DIR, is_supabase_enabled=False, rate limiters, ADMIN_PASSKEY,
FLW_PUBLIC_KEY, FLW_SECRET_HASH, and LAGOS_TEST_MODE so all tests pass cleanly under BOTH
LAGOS_TEST_MODE=0 and LAGOS_TEST_MODE=1 without touching production state or live networks.
"""
import base64
import http.client
import http.server
import io
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import api.index as vercel_api
from server import config, db as db_mod, email_service as email_mod, validators as val_mod
from server.app import DirectoryAppHandler, admin_limiter
from server.rate_limiter import limiter


class _QuietThreadingHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class _M3HTTPTestBase(unittest.TestCase):
    ADMIN_KEY = "m3-secure-admin-passkey-2026"
    WEBHOOK_HASH = "m3-flw-webhook-secret-hash"

    @classmethod
    def setUpClass(cls):
        cls._tmp_dir = tempfile.TemporaryDirectory()
        cls.temp_db_path = os.path.join(cls._tmp_dir.name, "m3_sec.db")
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
            patch.object(config, "FLW_PUBLIC_KEY", "FLWPUBK_TEST-m3-unit"),
            patch.object(config, "FLW_SECRET_HASH", cls.WEBHOOK_HASH),
            patch.object(config, "SUPABASE_KEY", ""),
            patch.object(config, "APP_BASE_URL", "https://lagosupdates.com/directory"),
            patch.dict(os.environ, {
                "LAGOS_TEST_MODE": "1",
                "FIREBASE_PROJECT_ID": "test-lagos-project",
                "LOG_PATH": cls.temp_email_log,
                "RESEND_API_KEY": "",
                "MAILGUN_API_KEY": "",
                "SMTP_HOST": "",
            }),
        ]
        for p in cls._patches:
            p.start()

        limiter.clear()
        admin_limiter.clear()
        db_mod.init_db()

        cls.httpd = _QuietThreadingHTTPServer(("127.0.0.1", 0), DirectoryAppHandler)
        cls.port = cls.httpd.server_address[1]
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
        admin_limiter.clear()

    def _req_raw(self, method: str, path: str, raw_body: bytes | None = None, headers: dict | None = None):
        hdrs = dict(headers or {})
        if raw_body is not None:
            hdrs.setdefault("Content-Type", "application/json")
            hdrs.setdefault("Content-Length", str(len(raw_body)))
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, body=raw_body, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read()
            resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except Exception:
                parsed = None
            return resp.status, resp_hdrs, raw, parsed
        finally:
            conn.close()

    def _req(self, method: str, path: str, body_json=None, headers: dict | None = None):
        payload = json.dumps(body_json).encode("utf-8") if body_json is not None else None
        return self._req_raw(method, path, raw_body=payload, headers=headers)

    def _register_vendor(self, email: str, business_name: str = "M3 Test Biz"):
        code, _, _, data = self._req(
            "POST",
            "/api/vendor/register",
            body_json={
                "email": email,
                "password": "StrongPassword123!",
                "business_name": business_name,
                "whatsapp": "08031234567",
                "rc_number": "RC 1849201",
            },
        )
        self.assertEqual(code, 201, f"Register failed: {data}")
        return data["token"], data["vendor"]

    def _create_submission(self, token: str, email: str, business_name: str, plan_tier: str = "verified"):
        code, _, _, data = self._req(
            "POST",
            "/api/submissions",
            body_json={
                "business_name": business_name,
                "rc_number": "RC 1849201",
                "category": "restaurant",
                "area": "Victoria Island",
                "description": "Upscale culinary and hospitality venue in Victoria Island.",
                "price_range": "₦25,000 - ₦60,000",
                "whatsapp": "08031234567",
                "plan_tier": plan_tier,
                "contact_name": "Owner",
                "contact_email": email,
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(code, 201, f"Submission failed: {data}")
        return data["submission_id"]


class TestItem13StaticSecurityAndUploads(_M3HTTPTestBase):
    def test_lfi_traversal_dot_segments_and_header_spoof_blocked(self):
        # Spoofed X-Forwarded-Uri / X-Matched-Path must NOT bypass /.env protection
        code, _, _, _ = self._req(
            "GET",
            "/.env",
            headers={"X-Forwarded-Uri": "/index.html", "X-Matched-Path": "/index.html"},
        )
        self.assertEqual(code, 403)

        for bad_path in (
            "/.env",
            "/%2eenv",
            "/%252eenv",
            "/img/../.env",
            "/css/../server/config.py",
            "/.git/config",
            "/data/directory.db",
            "/server/app.py",
            "/scripts/generate_supabase_sql.py",
            "/tests/test_api.py",
            "/main.py",
            "/passenger_wsgi.py",
            "/vercel.json",
            "/img/",
            "/css/",
            "/js/",
            "/scripts/",
        ):
            st, _, _, _ = self._req("GET", bad_path)
            self.assertEqual(st, 403, f"Expected 403 for {bad_path}, got {st}")

    def test_uploads_serving_and_traversal_protection(self):
        png_bytes = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\x0bIDATx\x9cc`\x00\x02"
            b"\x00\x00\x05\x00\x01\x0d\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        with open(os.path.join(self.temp_upload_dir, "valid_test.png"), "wb") as f:
            f.write(png_bytes)
        with open(os.path.join(self.temp_upload_dir, "evil.html"), "w", encoding="utf-8") as f:
            f.write("<script>alert(1)</script>")

        st, hdrs, raw, _ = self._req("GET", "/uploads/valid_test.png")
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("content-type"), "image/png")
        self.assertEqual(hdrs.get("x-content-type-options"), "nosniff")
        self.assertEqual(raw, png_bytes)

        self.assertEqual(self._req("GET", "/uploads/missing_999.png")[0], 404)
        self.assertEqual(self._req("GET", "/uploads/evil.html")[0], 403)
        self.assertEqual(self._req("GET", "/uploads/../.env")[0], 403)

    def test_head_and_unsupported_methods_and_security_headers(self):
        st_h, hdrs_h, raw_h, _ = self._req("HEAD", "/api/health")
        self.assertEqual(st_h, 200)
        self.assertEqual(raw_h, b"")
        self.assertEqual(hdrs_h.get("x-content-type-options"), "nosniff")

        st_env_h, _, raw_env_h, _ = self._req("HEAD", "/.env")
        self.assertEqual(st_env_h, 403)
        self.assertEqual(raw_env_h, b"")

        st_html, hdrs_html, _, _ = self._req("GET", "/index.html")
        self.assertEqual(st_html, 200)
        self.assertEqual(hdrs_html.get("x-content-type-options"), "nosniff")
        self.assertEqual(hdrs_html.get("x-frame-options"), "SAMEORIGIN")
        self.assertIn("referrer-policy", hdrs_html)
        self.assertIn("permissions-policy", hdrs_html)
        self.assertIn("content-security-policy", hdrs_html)

        for method in ("PUT", "DELETE", "PATCH"):
            st_m, _, _, data_m = self._req(method, "/api/listings")
            self.assertEqual(st_m, 405)
            self.assertIsInstance(data_m, dict)

    def test_cors_blocks_untrusted_origin_and_allows_trusted(self):
        st, hdrs, _, _ = self._req("GET", "/api/health", headers={"Origin": "https://evil.attacker.example"})
        self.assertEqual(st, 200)
        self.assertNotEqual(hdrs.get("access-control-allow-origin"), "*")
        self.assertEqual(hdrs.get("access-control-allow-origin"), "https://lagosupdates.com")
        self.assertEqual(hdrs.get("vary"), "Origin")


class TestItem14AdminAndAuthSecurity(_M3HTTPTestBase):
    def test_admin_fail_closed_empty_passkey_and_query_key_banned(self):
        # Query-string ?admin_key= must always return 401
        st_q, _, _, _ = self._req("GET", f"/api/admin/metrics?admin_key={self.ADMIN_KEY}")
        self.assertEqual(st_q, 401)

        # Empty ADMIN_PASSKEY must fail closed even if X-Admin-Key is ""
        with patch.object(config, "ADMIN_PASSKEY", ""):
            st_empty, _, _, _ = self._req("GET", "/api/admin/metrics", headers={"X-Admin-Key": ""})
            self.assertEqual(st_empty, 401)

    def test_admin_auth_rate_limited_after_repeated_failures(self):
        for i in range(10):
            st, _, _, _ = self._req("GET", "/api/admin/metrics", headers={"X-Admin-Key": f"bad-{i}"})
            self.assertEqual(st, 401)
        st_locked, _, _, _ = self._req("GET", "/api/admin/metrics", headers={"X-Admin-Key": "bad-11"})
        self.assertEqual(st_locked, 429)

    def test_bearer_only_auth_and_logout_revokes_session(self):
        token, _ = self._register_vendor("bearer_m3@lagos.ng", "Bearer Biz")

        # Legacy headers and query params rejected
        for hdr in ({"X-Vendor-Token": token}, {"X-Session-Token": token}):
            self.assertEqual(self._req("GET", "/api/vendor/me", headers=hdr)[0], 401)
        for q in ("token", "session_token", "vendor_token", "access_token"):
            self.assertEqual(self._req("GET", f"/api/vendor/me?{q}={token}")[0], 401)
            self.assertEqual(self._req("GET", f"/api/auth/me?{q}={token}")[0], 401)

        # Bearer works
        self.assertEqual(self._req("GET", "/api/vendor/me", headers={"Authorization": f"Bearer {token}"})[0], 200)

        # Logout revokes token
        st_out, _, _, _ = self._req("POST", "/api/auth/logout", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(st_out, 200)
        self.assertEqual(self._req("GET", "/api/vendor/me", headers={"Authorization": f"Bearer {token}"})[0], 401)
        self.assertEqual(self._req("GET", "/api/auth/me", headers={"Authorization": f"Bearer {token}"})[0], 401)

    def test_auth_verify_ignores_attacker_email_and_prevents_uid_takeover(self):
        # 1. Firebase mock token ignores body["email"]
        st, _, _, data = self._req(
            "POST",
            "/api/auth/verify",
            body_json={
                "id_token": "mock_token_uid_real_1:realuser@lagos.ng:Real User",
                "email": "victim@lagos.ng",
            },
        )
        self.assertEqual(st, 200)
        self.assertEqual(data["user"]["email"], "realuser@lagos.ng")

        # 2. Different UID claiming same email returns 409 (not 500 or takeover)
        st_conflict, _, _, _ = self._req(
            "POST",
            "/api/auth/verify",
            body_json={"id_token": "mock_token_uid_attacker_2:realuser@lagos.ng:Attacker"},
        )
        self.assertEqual(st_conflict, 409)

        # 3. Supabase JWT also supported on /api/auth/verify
        header = base64.urlsafe_b64encode(json.dumps({"alg": "HS256"}).encode()).rstrip(b"=").decode()
        payload = base64.urlsafe_b64encode(
            json.dumps({
                "sub": "sb-sub-m3-1",
                "email": "sb_verify@lagos.ng",
                "aud": "authenticated",
                "role": "authenticated",
                "iss": f"{config.SUPABASE_URL.rstrip('/')}/auth/v1",
                "exp": int(time.time()) + 3600,
                "user_metadata": {"full_name": "SB User"},
            }).encode()
        ).rstrip(b"=").decode()
        st_sb, _, _, data_sb = self._req("POST", "/api/auth/verify", body_json={"id_token": f"{header}.{payload}.sig"})
        self.assertEqual(st_sb, 200)
        self.assertEqual(data_sb["user"]["email"], "sb_verify@lagos.ng")

    def test_vendor_signup_validation_and_login_anti_enumeration(self):
        # Invalid email / short password / invalid RC rejected
        st_bad_rc, _, _, _ = self._req(
            "POST",
            "/api/vendor/register",
            body_json={
                "email": "signup_badrc@lagos.ng",
                "password": "Password123!",
                "business_name": "Valid Biz",
                "rc_number": "INVALID",
            },
        )
        self.assertEqual(st_bad_rc, 422)

        st_short_pw, _, _, _ = self._req(
            "POST",
            "/api/vendor/register",
            body_json={
                "email": "signup_short@lagos.ng",
                "password": "123",
                "business_name": "Valid Biz",
            },
        )
        self.assertEqual(st_short_pw, 422)

        self._register_vendor("existing_enum@lagos.ng", "Existing Biz")

        # Anti-enumeration: identical error message for unknown email vs wrong password
        _, _, _, d_unknown = self._req(
            "POST",
            "/api/vendor/login",
            body_json={"email": "nobody_here@lagos.ng", "password": "SomePassword123!"},
        )
        _, _, _, d_wrong_pw = self._req(
            "POST",
            "/api/vendor/login",
            body_json={"email": "existing_enum@lagos.ng", "password": "WrongPassword123!"},
        )
        self.assertEqual(d_unknown.get("error"), d_wrong_pw.get("error"))


class TestItem15PaymentsAndWebhookHardening(_M3HTTPTestBase):
    def test_payments_config_gating_and_pricing_schema(self):
        st, _, _, data = self._req("GET", "/api/payments/config")
        self.assertEqual(st, 200)
        self.assertEqual(data["plans"]["verified"]["amount"], 30000)
        self.assertEqual(data["plans"]["featured_1w"]["amount"], 35000)
        self.assertEqual(data["plans"]["featured_2w"]["amount"], 60000)
        self.assertEqual(data["plans"]["featured"]["amount"], 100000)
        self.assertNotIn("featured_1m", data["plans"])
        self.assertEqual(data["boosts"]["1_week"]["amount"], 35000)
        self.assertEqual(data["boosts"]["2_weeks"]["amount"], 60000)
        self.assertEqual(data["boosts"]["1_month"]["amount"], 100000)
        self.assertEqual(data["renewal"]["1_month"]["amount"], 30000)
        self.assertEqual(data["renewal"]["1_month"]["days"], 30)

        with patch.object(config, "FLW_PUBLIC_KEY", ""):
            _, _, _, d_prod = self._req("GET", "/api/payments/config")
            self.assertEqual(d_prod["public_key"], "")

    def test_webhook_fail_closed_and_null_safe(self):
        body = {"event": "charge.completed", "data": {"status": "successful", "tx_ref": "x", "amount": 30000}}
        # Wrong / missing verif-hash -> 401
        self.assertEqual(self._req("POST", "/api/payments/webhook", body_json=body)[0], 401)
        self.assertEqual(
            self._req("POST", "/api/payments/webhook", body_json=body, headers={"verif-hash": "wrong"})[0],
            401,
        )
        # Empty FLW_SECRET_HASH -> fail closed 401
        with patch.object(config, "FLW_SECRET_HASH", ""):
            self.assertEqual(
                self._req("POST", "/api/payments/webhook", body_json=body, headers={"verif-hash": ""})[0],
                401,
            )
        # Null meta / null customer -> 200 (no 500 AttributeError)
        st_null, _, _, _ = self._req(
            "POST",
            "/api/payments/webhook",
            body_json={
                "event": "charge.completed",
                "data": {"id": 1, "tx_ref": "null_meta_tx", "amount": 100, "status": "successful", "meta": None, "customer": None},
            },
            headers={"verif-hash": self.WEBHOOK_HASH},
        )
        self.assertEqual(st_null, 200)

    def test_boost_metadata_forwarding_in_verify_and_webhook(self):
        # Ensures intent['metadata'] overrides/forwards exact 7d & 14d boost durations into fulfill_payment()
        token, _ = self._register_vendor("boost_meta@lagos.ng", "Boost Meta Biz")
        sub_id = self._create_submission(token, "boost_meta@lagos.ng", "Boost Meta Bistro")
        _, _, _, app_data = self._req(
            "POST",
            f"/api/admin/submissions/{sub_id}/approve",
            headers={"X-Admin-Key": self.ADMIN_KEY},
        )
        listing_id = app_data["listing_id"]

        # 1. Verify path with 1_week boost (7 days) even when client sends conflicting duration in verify body
        _, _, _, i1 = self._req(
            "POST",
            "/api/payments/intent",
            body_json={"payment_type": "boost", "target_id": listing_id, "duration": "1_week"},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(i1["amount"], 35000)
        st_v1, _, _, _ = self._req(
            "POST",
            "/api/payments/verify",
            body_json={
                "transaction_id": "mock_boost_1w",
                "tx_ref": i1["tx_ref"],
                "payment_type": "boost",
                "target_id": listing_id,
                "metadata": {"duration": "1_month"},
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(st_v1, 200)

        _, _, _, d1 = self._req("GET", f"/api/listings/{listing_id}")
        fu1 = datetime.fromisoformat(d1["listing"]["featuredUntil"].rstrip("Z")).replace(tzinfo=timezone.utc)
        days1 = (fu1 - datetime.now(timezone.utc)).total_seconds() / 86400.0
        self.assertGreater(days1, 6.5)
        self.assertLess(days1, 7.5, f"1_week boost must grant ~7 days, got {days1}")

        # Reset featured_until cleanly, then test webhook path with 2_weeks boost (14 days) and empty webhook meta
        conn = sqlite3.connect(self.temp_db_path)
        try:
            conn.execute("UPDATE listings SET promoted = 0, featured_until = '' WHERE id = ?", (listing_id,))
            conn.commit()
        finally:
            conn.close()

        _, _, _, i2 = self._req(
            "POST",
            "/api/payments/intent",
            body_json={"payment_type": "boost", "target_id": listing_id, "duration": "2_weeks"},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(i2["amount"], 60000)
        st_wh, _, _, _ = self._req(
            "POST",
            "/api/payments/webhook",
            body_json={
                "event": "charge.completed",
                "data": {
                    "id": 889911,
                    "tx_ref": i2["tx_ref"],
                    "flw_ref": "FLW_2W_META",
                    "amount": 60000,
                    "currency": "NGN",
                    "status": "successful",
                    "meta": None,
                    "customer": {"email": "boost_meta@lagos.ng"},
                },
            },
            headers={"verif-hash": self.WEBHOOK_HASH},
        )
        self.assertEqual(st_wh, 200)

        _, _, _, d2 = self._req("GET", f"/api/listings/{listing_id}")
        fu2 = datetime.fromisoformat(d2["listing"]["featuredUntil"].rstrip("Z")).replace(tzinfo=timezone.utc)
        days2 = (fu2 - datetime.now(timezone.utc)).total_seconds() / 86400.0
        self.assertGreater(days2, 13.5)
        self.assertLess(days2, 14.5, f"2_weeks webhook boost must grant ~14 days, got {days2}")

    def test_production_mode_rejects_mock_transactions_even_if_outer_env_was_test_mode(self):
        token, _ = self._register_vendor("prod_mode_m3@lagos.ng", "Prod Mode Spot")
        sub_id = self._create_submission(token, "prod_mode_m3@lagos.ng", "Prod Mode Spot", plan_tier="verified")
        self._req("POST", f"/api/admin/submissions/{sub_id}/accept", headers={"X-Admin-Key": self.ADMIN_KEY})
        _, _, _, intent = self._req(
            "POST",
            "/api/payments/intent",
            body_json={"payment_type": "submission", "target_id": sub_id},
            headers={"Authorization": f"Bearer {token}"},
        )
        with patch.dict(os.environ, {"LAGOS_TEST_MODE": "0"}):
            st, _, _, _ = self._req(
                "POST",
                "/api/payments/verify",
                body_json={
                    "transaction_id": "mock_prod_reject_1",
                    "tx_ref": intent["tx_ref"],
                    "payment_type": "submission",
                    "target_id": sub_id,
                },
                headers={"Authorization": f"Bearer {token}"},
            )
            self.assertEqual(st, 400)

    def test_omitted_tx_ref_cross_target_payment_replay_rejected(self):
        tok_a, _ = self._register_vendor("replay_a@lagos.ng", "Replay Biz A")
        tok_b, _ = self._register_vendor("replay_b@lagos.ng", "Replay Biz B")

        sub_a = self._create_submission(tok_a, "replay_a@lagos.ng", "Replay Spot A", plan_tier="verified")
        sub_b = self._create_submission(tok_b, "replay_b@lagos.ng", "Replay Spot B", plan_tier="verified")

        st_int, _, _, intent_a = self._req(
            "POST",
            "/api/payments/intent",
            body_json={"payment_type": "submission", "target_id": sub_a},
            headers={"Authorization": f"Bearer {tok_a}"},
        )
        self.assertEqual(st_int, 200)
        tx_ref_a = intent_a["tx_ref"]

        # Case 1: Flutterwave tx_data.tx_ref matches intent_a (sub_A), caller omits tx_ref and targets sub_B -> 400
        stub_tx_data = {
            "id": 888999,
            "tx_ref": tx_ref_a,
            "flw_ref": "FLW-REPLAY-1",
            "amount": 30000.0,
            "currency": "NGN",
            "status": "successful",
        }
        with patch("server.app.verify_flutterwave_transaction", return_value=(True, stub_tx_data)):
            st_rep, _, _, d_rep = self._req(
                "POST",
                "/api/payments/verify",
                body_json={
                    "transaction_id": "888999",
                    "payment_type": "submission",
                    "target_id": sub_b,
                },
            )
            self.assertEqual(st_rep, 400, f"Cross-target replay must be rejected with 400, got {d_rep}")

        # Case 2: Flutterwave tx_data.meta points to sub_A while caller omits tx_ref and targets sub_B -> 400
        stub_meta_tx = {
            "id": 889000,
            "tx_ref": "LU_UNTRACKED_META_A",
            "flw_ref": "FLW-REPLAY-2",
            "amount": 30000.0,
            "currency": "NGN",
            "status": "successful",
            "meta": {"payment_type": "submission", "target_id": sub_a},
        }
        with patch("server.app.verify_flutterwave_transaction", return_value=(True, stub_meta_tx)):
            st_meta, _, _, d_meta = self._req(
                "POST",
                "/api/payments/verify",
                body_json={
                    "transaction_id": "889000",
                    "payment_type": "submission",
                    "target_id": sub_b,
                },
            )
            self.assertEqual(st_meta, 400, f"Meta target mismatch must be rejected with 400, got {d_meta}")

        # sub_B MUST remain unpaid
        st_pub, _, _, d_pub = self._req("GET", f"/api/submissions/{sub_b}/public")
        self.assertEqual(st_pub, 200)
        self.assertEqual(d_pub["submission"]["payment_status"], "unpaid")

    def test_two_webhooks_with_null_id_and_distinct_tx_refs_both_fulfill(self):
        tok_1, _ = self._register_vendor("wh_null_1@lagos.ng", "Null ID Biz 1")
        tok_2, _ = self._register_vendor("wh_null_2@lagos.ng", "Null ID Biz 2")

        sub_1 = self._create_submission(tok_1, "wh_null_1@lagos.ng", "Null ID Spot 1", plan_tier="verified")
        sub_2 = self._create_submission(tok_2, "wh_null_2@lagos.ng", "Null ID Spot 2", plan_tier="verified")

        _, _, _, i1 = self._req(
            "POST",
            "/api/payments/intent",
            body_json={"payment_type": "submission", "target_id": sub_1},
            headers={"Authorization": f"Bearer {tok_1}"},
        )
        _, _, _, i2 = self._req(
            "POST",
            "/api/payments/intent",
            body_json={"payment_type": "submission", "target_id": sub_2},
            headers={"Authorization": f"Bearer {tok_2}"},
        )

        for tx_ref in (i1["tx_ref"], i2["tx_ref"]):
            st, _, _, d = self._req(
                "POST",
                "/api/payments/webhook",
                body_json={
                    "event": "charge.completed",
                    "data": {
                        "id": None,
                        "tx_ref": tx_ref,
                        "flw_ref": None,
                        "amount": 30000,
                        "currency": "NGN",
                        "status": "successful",
                        "meta": None,
                        "customer": None,
                    },
                },
                headers={"verif-hash": self.WEBHOOK_HASH},
            )
            self.assertEqual(st, 200, f"Webhook failed for {tx_ref}: {d}")

        _, _, _, p1 = self._req("GET", f"/api/submissions/{sub_1}/public")
        _, _, _, p2 = self._req("GET", f"/api/submissions/{sub_2}/public")
        self.assertEqual(p1["submission"]["payment_status"], "paid")
        self.assertEqual(p2["submission"]["payment_status"], "paid")


class TestItem16And17VendorIDORAdminAndVercel(_M3HTTPTestBase):
    def test_vendor_idor_pii_masking_and_admin_accept_guards(self):
        tok_a, _ = self._register_vendor("owner_a@lagos.ng", "Owner A Kitchen")
        tok_b, _ = self._register_vendor("attacker_b@lagos.ng", "Owner A Kitchen")

        sub_id = self._create_submission(tok_a, "owner_a@lagos.ng", "Owner A Kitchen", plan_tier="featured_2w")

        # Public submission lookup masks PII and reports 60000
        st_pub, _, raw_pub, d_pub = self._req("GET", f"/api/submissions/{sub_id}/public")
        self.assertEqual(st_pub, 200)
        self.assertEqual(d_pub["submission"]["amount"], 60000)
        self.assertNotIn(b"owner_a@lagos.ng", raw_pub)
        self.assertNotIn(b"1849201", raw_pub)
        self.assertNotIn(b"08031234567", raw_pub)

        # Admin accept preserves featured_2w (60000)
        st_acc, _, _, d_acc = self._req(
            "POST",
            f"/api/admin/submissions/{sub_id}/accept",
            headers={"X-Admin-Key": self.ADMIN_KEY},
        )
        self.assertEqual(st_acc, 200)
        self.assertEqual(d_acc["plan_tier"], "featured_2w")
        self.assertEqual(d_acc["amount"], 60000)

        # Approve and test Vendor B IDOR -> 403
        _, _, _, d_app = self._req(
            "POST",
            f"/api/admin/submissions/{sub_id}/approve",
            headers={"X-Admin-Key": self.ADMIN_KEY},
        )
        lid = d_app["listing_id"]

        # Accepting already-approved submission returns 409
        st_reacc, _, _, _ = self._req(
            "POST",
            f"/api/admin/submissions/{sub_id}/accept",
            headers={"X-Admin-Key": self.ADMIN_KEY},
        )
        self.assertEqual(st_reacc, 409)

        for action in ("request-edit", "request-delete", "renew", "boost"):
            st_idor, _, _, _ = self._req(
                "POST",
                f"/api/vendor/listings/{lid}/{action}",
                body_json={},
                headers={"Authorization": f"Bearer {tok_b}"},
            )
            self.assertEqual(st_idor, 403, f"IDOR failed on {action}")

        # Missing listing on view / admin boost / bad days
        self.assertEqual(self._req("POST", "/api/listings/nonexistent-999/view")[0], 404)
        self.assertEqual(
            self._req("POST", f"/api/admin/listings/{lid}/boost?days=notanint", headers={"X-Admin-Key": self.ADMIN_KEY})[0],
            400,
        )
        self.assertEqual(
            self._req("POST", f"/api/admin/listings/{lid}/boost?days=45", headers={"X-Admin-Key": self.ADMIN_KEY})[0],
            400,
        )
        self.assertEqual(
            self._req("POST", "/api/admin/listings/nonexistent-999/boost?days=7", headers={"X-Admin-Key": self.ADMIN_KEY})[0],
            404,
        )

    def test_vercel_adapter_path_restoration_and_config(self):
        with open(os.path.join(BASE_DIR, "vercel.json"), "r", encoding="utf-8") as f:
            vcfg = json.load(f)
        self.assertTrue(vcfg.get("cleanUrls"))
        self.assertEqual(vcfg["rewrites"][0]["destination"], "/api/index?__path=/api/$1")

        # Simulate Vercel rewritten request into api.index.handler
        class _InMemVercel(vercel_api.handler):
            def __init__(self, method: str, path: str):
                self.rfile = io.BytesIO(b"")
                self.wfile = io.BytesIO()
                self.command = method
                self.path = path
                self.request_version = "HTTP/1.1"
                self.requestline = f"{method} {path} HTTP/1.1"
                self.headers = {}
                self.client_address = ("127.0.0.1", 12345)
                self.server = None
                self.close_connection = False
                self.directory = BASE_DIR
                self._reset_resp_headers_state()

        h_ok = _InMemVercel("GET", "/api/index?__path=/api/listings&category=hotel")
        h_ok.do_GET()
        raw_ok = h_ok.wfile.getvalue()
        self.assertIn(b"200 OK", raw_ok.split(b"\r\n", 1)[0])
        body_ok = json.loads(raw_ok.split(b"\r\n\r\n", 1)[1].decode("utf-8"))
        self.assertTrue(body_ok["success"])

        # Traversal attempt in __path must NOT expose /.env
        h_bad = _InMemVercel("GET", "/api/index?__path=/../.env")
        h_bad.do_GET()
        raw_bad = h_bad.wfile.getvalue()
        self.assertIn(b"404", raw_bad.split(b"\r\n", 1)[0])
        self.assertNotIn(b"ADMIN_PASSKEY", raw_bad)

    def test_concurrent_requests_handled_by_threading_server(self):
        results = []

        def _worker():
            st, _, _, data = self._req("GET", "/api/health")
            results.append((st, data.get("status") if data else None))

        threads = [threading.Thread(target=_worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        self.assertEqual(len(results), 8)
        self.assertTrue(all(st == 200 and s == "ok" for st, s in results))

    def test_malformed_json_types_and_non_string_fields_return_clean_400(self):
        tok, _ = self._register_vendor("fuzz_owner@lagos.ng", "Fuzz Owner Cafe")
        sub_id = self._create_submission(tok, "fuzz_owner@lagos.ng", "Fuzz Owner Cafe", plan_tier="verified")
        _, _, _, d_app = self._req(
            "POST",
            f"/api/admin/submissions/{sub_id}/approve",
            headers={"X-Admin-Key": self.ADMIN_KEY},
        )
        lid = d_app["listing_id"]

        # 1. Public & vendor endpoints with non-dict JSON payloads (list/int/str/bool/null)
        non_dict_payloads = [b'["1_week"]', b"123", b'"abc"', b"true", b"null", b"{not-json"]
        for raw in non_dict_payloads:
            st_notify, _, _, d_notify = self._req_raw("POST", f"/api/listings/{lid}/notify-reviews", raw_body=raw)
            self.assertEqual(st_notify, 400, f"notify-reviews failed for {raw!r}: {d_notify}")
            self.assertIsInstance(d_notify, dict)

            st_login, _, _, d_login = self._req_raw("POST", "/api/vendor/login", raw_body=raw)
            self.assertEqual(st_login, 400, f"vendor/login failed for {raw!r}: {d_login}")
            self.assertIsInstance(d_login, dict)

            st_reg, _, _, d_reg = self._req_raw("POST", "/api/vendor/register", raw_body=raw)
            self.assertEqual(st_reg, 400, f"vendor/register failed for {raw!r}: {d_reg}")

            st_auth, _, _, d_auth = self._req_raw("POST", "/api/auth/verify", raw_body=raw)
            self.assertEqual(st_auth, 400, f"auth/verify failed for {raw!r}: {d_auth}")

            for action in ("boost", "request-edit", "request-delete", "renew"):
                st_act, _, _, d_act = self._req_raw(
                    "POST",
                    f"/api/vendor/listings/{lid}/{action}",
                    raw_body=raw,
                    headers={"Authorization": f"Bearer {tok}"},
                )
                self.assertEqual(st_act, 400, f"{action} failed for {raw!r}: {d_act}")
                self.assertIsInstance(d_act, dict)

        # 2. Empty body (0 bytes) on optional-body endpoints still succeeds cleanly
        for opt_action in ("request-delete", "renew"):
            st_empty, _, _, d_empty = self._req_raw(
                "POST",
                f"/api/vendor/listings/{lid}/{opt_action}",
                raw_body=None,
                headers={"Authorization": f"Bearer {tok}"},
            )
            self.assertEqual(st_empty, 200, f"Empty body failed on {opt_action}: {d_empty}")

        # 3. Non-string fields inside JSON dict payloads must return clean 400 (never 500 or socket drop)
        bad_dict_cases = [
            ("POST", "/api/vendor/login", {"email": 12345, "password": "abc"}, None),
            ("POST", "/api/vendor/login", {"email": "fuzz_owner@lagos.ng", "password": ["abc"]}, None),
            ("POST", "/api/vendor/register", {"email": 123, "password": "Password123!", "business_name": ["Biz"]}, None),
            ("POST", "/api/auth/verify", {"id_token": 12345}, None),
            ("POST", f"/api/listings/{lid}/notify-reviews", {"phone": ["08031234567"]}, None),
            ("POST", f"/api/listings/{lid}/notify-reviews", {"phone": 8031234567}, None),
            ("POST", f"/api/vendor/listings/{lid}/boost", {"duration": ["1_week"]}, {"Authorization": f"Bearer {tok}"}),
            ("POST", "/api/reviews", {"listing_id": lid, "comment": ["great"], "star_rating": 5}, {"Authorization": f"Bearer {tok}"}),
            ("POST", "/api/vendor/profile", {"business_name": 123, "cac_number": "RC 1849201", "whatsapp": "08031234567"}, {"Authorization": f"Bearer {tok}"}),
            ("POST", "/api/payments/intent", {"payment_type": ["submission"], "target_id": sub_id}, {"Authorization": f"Bearer {tok}"}),
            ("POST", "/api/payments/verify", {"transaction_id": ["tx1"], "tx_ref": "x"}, None),
            ("POST", "/api/admin/offers/send", {"to_email": ["a@b.com"], "offer_title": "Hi", "offer_details": "Details"}, {"X-Admin-Key": self.ADMIN_KEY}),
        ]
        for method, path, payload, hdrs in bad_dict_cases:
            st, _, _, data = self._req(method, path, body_json=payload, headers=hdrs)
            self.assertEqual(st, 400, f"Expected 400 on {path} with {payload}, got {st}: {data}")
            self.assertIsInstance(data, dict)

    def test_reviews_rejects_non_finite_and_non_integer_ratings_without_overflow(self):
        tok, _ = self._register_vendor("rev_overflow@lagos.ng", "Review Overflow Spot")
        sub_id = self._create_submission(tok, "rev_overflow@lagos.ng", "Review Overflow Spot", plan_tier="verified")
        _, _, _, d_app = self._req(
            "POST",
            f"/api/admin/submissions/{sub_id}/approve",
            headers={"X-Admin-Key": self.ADMIN_KEY},
        )
        lid = d_app["listing_id"]

        bad_ratings_raw = [
            "1e309",
            "Infinity",
            "-Infinity",
            "NaN",
            "true",
            "false",
            "3.5",
            '"abc"',
            "10" + ("0" * 400),
            '["5"]',
        ]
        for raw_val in bad_ratings_raw:
            raw_body = (
                f'{{"listing_id": {json.dumps(lid)}, "star_rating": {raw_val}, "comment": "Great spot in Ikoyi!"}}'
            ).encode("utf-8")
            st, _, _, data = self._req_raw(
                "POST",
                "/api/reviews",
                raw_body=raw_body,
                headers={"Authorization": f"Bearer {tok}"},
            )
            self.assertIn(st, (400, 422), f"Expected 400/422 for star_rating={raw_val}, got {st}: {data}")
            self.assertIsInstance(data, dict)

        # Valid integer rating still succeeds
        st_ok, _, _, d_ok = self._req(
            "POST",
            "/api/reviews",
            body_json={"listing_id": lid, "star_rating": 5, "comment": "Great spot in Ikoyi!"},
            headers={"Authorization": f"Bearer {tok}"},
        )
        self.assertEqual(st_ok, 201, f"Valid review failed: {d_ok}")

    def test_submissions_rejects_non_string_fields_and_invalid_photos(self):
        tok, _ = self._register_vendor("sub_types@lagos.ng", "Submission Types Biz")
        base_valid = {
            "business_name": "Valid Lagos Spot",
            "rc_number": "RC 777111",
            "category": "restaurant",
            "area": "Ikoyi",
            "description": "Valid description here for testing.",
            "price_range": "₦20,000 - ₦50,000",
            "whatsapp": "08031234567",
            "instagram": "@validspot",
            "drive_link": "https://example.com/photos",
            "plan_tier": "verified",
            "contact_name": "John Doe",
            "contact_email": "sub_types@lagos.ng",
            "photos": [],
        }

        bad_overrides = [
            {"business_name": ["x"]},
            {"business_name": 12345},
            {"rc_number": ["RC 777111"]},
            {"category": ["restaurant"]},
            {"area": {"name": "Ikoyi"}},
            {"description": 1234567890123},
            {"price_range": 50000},
            {"whatsapp": True},
            {"instagram": ["ig"]},
            {"drive_link": 999},
            {"plan_tier": ["verified"]},
            {"contact_name": 42},
            {"contact_email": ["sub_types@lagos.ng"]},
            {"photos": [123]},
            {"photos": "not-a-list"},
        ]
        for override in bad_overrides:
            payload = dict(base_valid)
            payload.update(override)
            st, _, _, data = self._req(
                "POST",
                "/api/submissions",
                body_json=payload,
                headers={"Authorization": f"Bearer {tok}"},
            )
            self.assertEqual(st, 400, f"Expected 400 for override={override}, got {st}: {data}")
            self.assertIsInstance(data, dict)

        # Overflow-sized integers in payment verify / webhook return 400 cleanly
        sub_id = self._create_submission(tok, "sub_types@lagos.ng", "Overflow Pay Spot", plan_tier="verified")
        huge_int_json = "9" * 400
        st_v, _, _, d_v = self._req_raw(
            "POST",
            "/api/payments/verify",
            raw_body=(
                f'{{"transaction_id": "tx_huge_1", "payment_type": "submission", "target_id": {json.dumps(sub_id)}, "expected_amount": {huge_int_json}}}'
            ).encode("utf-8"),
        )
        self.assertEqual(st_v, 400, f"Expected 400 on huge expected_amount, got {st_v}: {d_v}")
        self.assertIsInstance(d_v, dict)

        st_w, _, _, d_w = self._req_raw(
            "POST",
            "/api/payments/webhook",
            raw_body=(
                f'{{"event": "charge.completed", "data": {{"id": 1, "tx_ref": "tx_huge_wh", "amount": {huge_int_json}, "currency": "NGN", "status": "successful", "meta": {{"payment_type": "submission", "target_id": {json.dumps(sub_id)}}}}}}}'
            ).encode("utf-8"),
            headers={"verif-hash": self.WEBHOOK_HASH},
        )
        self.assertEqual(st_w, 400, f"Expected 400 on huge webhook amount, got {st_w}: {d_w}")
        self.assertIsInstance(d_w, dict)


if __name__ == "__main__":
    unittest.main()
