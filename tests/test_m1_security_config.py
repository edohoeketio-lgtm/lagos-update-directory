"""
Milestone 1 (M1) Security, Config, Unified Pricing, Auth & Schema Parity Tests.
Covers M1 Items 1-6 cleanly with isolated environment state.
"""
import base64
import importlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import server.config as config
from server.firebase_auth import verify_firebase_token
from server.supabase_db import (
    supabase_get_listings,
    supabase_sync_listing,
    verify_supabase_token,
)


def _mock_urlopen_json(payload: dict, status: int = 200):
    resp = MagicMock()
    resp.status = status
    resp.read.return_value = json.dumps(payload).encode("utf-8")
    resp.__enter__ = MagicMock(return_value=resp)
    resp.__exit__ = MagicMock(return_value=False)
    return resp


class TestM1SecurityAndConfig(unittest.TestCase):
    # --- Item 1: Baseline file restoration ---
    def test_item1_no_null_bytes_in_restored_files(self):
        for rel_path in ("server/config.py", "vendor.html"):
            full_path = os.path.join(BASE_DIR, rel_path)
            self.assertTrue(os.path.isfile(full_path), f"Missing {rel_path}")
            with open(full_path, "rb") as f:
                data = f.read()
            self.assertGreater(len(data), 0, f"{rel_path} must not be empty")
            self.assertNotIn(b"\x00", data, f"{rel_path} contains null bytes")

        with open(os.path.join(BASE_DIR, "vendor.html"), "r", encoding="utf-8") as f:
            vendor_html = f.read().strip()
        self.assertTrue(vendor_html.startswith("<!DOCTYPE html>"))
        self.assertTrue(vendor_html.endswith("</html>"))

    # --- Item 2: .env loader, APP_BASE_URL, FLW_PUBLIC_KEY, Unified Pricing ---
    def test_item2_env_loader_strips_quotes_and_respects_precedence(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            env_file = os.path.join(tmpdir, ".env")
            with open(env_file, "w", encoding="utf-8") as f:
                f.write(
                    "# comment line\n"
                    "\n"
                    'DOUBLE_QUOTED="hello world"\n'
                    "SINGLE_QUOTED='single=value'\n"
                    'export EXPORTED_KEY="exported_val"\n'
                    "EXISTING_KEY=from_file\n"
                    "SPACED_KEY =  plain_val  \n"
                )
            with patch.dict(os.environ, {"EXISTING_KEY": "already_set"}, clear=True):
                config.load_env_file(env_file)
                self.assertEqual(os.environ.get("DOUBLE_QUOTED"), "hello world")
                self.assertEqual(os.environ.get("SINGLE_QUOTED"), "single=value")
                self.assertEqual(os.environ.get("EXPORTED_KEY"), "exported_val")
                self.assertEqual(os.environ.get("EXISTING_KEY"), "already_set")
                self.assertEqual(os.environ.get("SPACED_KEY"), "plain_val")

    def test_item2_app_base_url_and_flw_public_key_gating(self):
        try:
            with patch.dict(os.environ, {"LAGOS_TEST_MODE": "0", "FLW_PUBLIC_KEY": ""}, clear=False):
                os.environ.pop("APP_BASE_URL", None)
                importlib.reload(config)
                self.assertEqual(config.APP_BASE_URL, "https://lagosupdates.com/directory")
                self.assertEqual(config.FLW_PUBLIC_KEY, "")

            with patch.dict(
                os.environ,
                {
                    "LAGOS_TEST_MODE": "1",
                    "FLW_PUBLIC_KEY": "",
                    "APP_BASE_URL": "https://example.com/dir/",
                },
                clear=False,
            ):
                importlib.reload(config)
                self.assertEqual(config.APP_BASE_URL, "https://example.com/dir")
                self.assertTrue(config.FLW_PUBLIC_KEY.startswith("FLWPUBK_TEST-"))
        finally:
            importlib.reload(config)

    def test_item2_unified_pricing_contract_and_helpers(self):
        self.assertEqual(config.PLAN_PRICING["verified"], {
            "label": "Standard Verified Listing", "amount": 30000, "active_days": 30, "featured_days": 0, "promoted": False
        })
        self.assertEqual(config.PLAN_PRICING["featured_1w"], {
            "label": "1-Week Featured", "amount": 35000, "active_days": 30, "featured_days": 7, "promoted": True
        })
        self.assertEqual(config.PLAN_PRICING["featured_2w"], {
            "label": "2-Week Featured", "amount": 60000, "active_days": 30, "featured_days": 14, "promoted": True
        })
        self.assertEqual(config.PLAN_PRICING["featured"], {
            "label": "1-Month Featured", "amount": 100000, "active_days": 30, "featured_days": 30, "promoted": True
        })
        self.assertEqual(config.PLAN_PRICING["featured_1m"], {
            "label": "1-Month Featured", "amount": 100000, "active_days": 30, "featured_days": 30, "promoted": True
        })
        self.assertEqual(config.BOOST_PRICING["1_week"], {"label": "1-Week Featured Boost", "amount": 35000, "days": 7})
        self.assertEqual(config.BOOST_PRICING["2_weeks"], {"label": "2-Week Featured Boost", "amount": 60000, "days": 14})
        self.assertEqual(config.BOOST_PRICING["1_month"], {"label": "1-Month Featured Boost", "amount": 100000, "days": 30})
        self.assertEqual(config.RENEWAL_PRICING["1_month"], {"label": "Monthly Listing Renewal", "amount": 30000, "days": 30})

        self.assertEqual(config.get_plan_pricing(None)["amount"], 30000)
        self.assertEqual(config.get_plan_pricing("")["amount"], 30000)
        self.assertEqual(config.get_plan_pricing("standard")["amount"], 30000)
        self.assertEqual(config.get_plan_pricing("FEATURED_1W")["featured_days"], 7)
        self.assertIsNone(config.get_plan_pricing("unknown_plan"))

        # Mutating returned dict must not mutate PLAN_PRICING
        copy_plan = config.get_plan_pricing("verified")
        copy_plan["amount"] = 1
        self.assertEqual(config.PLAN_PRICING["verified"]["amount"], 30000)

        self.assertEqual(config.get_boost_pricing(None)["days"], 30)
        self.assertEqual(config.get_boost_pricing("1_week")["amount"], 35000)
        self.assertIsNone(config.get_boost_pricing("bogus"))

        self.assertEqual(config.get_renewal_pricing(None)["days"], 30)
        self.assertEqual(config.get_renewal_pricing("renewal")["amount"], 30000)
        self.assertEqual(config.get_renewal_pricing("1_month")["amount"], 30000)
        self.assertIsNone(config.get_renewal_pricing("bogus"))

    # --- Item 3: ADMIN_PASSKEY fail-closed, .env.example, .gitignore ---
    def test_item3_admin_passkey_fail_closed_and_password_fallback(self):
        real_isfile = os.path.isfile
        try:
            # 1. Both unset and no .env file -> must fail closed to ""
            with patch.dict(os.environ, {}, clear=True):
                with patch("os.path.isfile", side_effect=lambda p: False if p.endswith(".env") else real_isfile(p)):
                    importlib.reload(config)
                    self.assertEqual(config.ADMIN_PASSKEY, "")
                    self.assertNotEqual(config.ADMIN_PASSKEY, "lagosupdates2026")

            # 2. Legacy ADMIN_PASSWORD fallback when ADMIN_PASSKEY is unset
            with patch.dict(os.environ, {"ADMIN_PASSWORD": "legacy-secret-value"}, clear=True):
                with patch("os.path.isfile", side_effect=lambda p: False if p.endswith(".env") else real_isfile(p)):
                    importlib.reload(config)
                    self.assertEqual(config.ADMIN_PASSKEY, "legacy-secret-value")

            # 3. ADMIN_PASSKEY takes precedence over ADMIN_PASSWORD
            with patch.dict(
                os.environ,
                {"ADMIN_PASSKEY": "primary-secret", "ADMIN_PASSWORD": "legacy-secret-value"},
                clear=True,
            ):
                with patch("os.path.isfile", side_effect=lambda p: False if p.endswith(".env") else real_isfile(p)):
                    importlib.reload(config)
                    self.assertEqual(config.ADMIN_PASSKEY, "primary-secret")
        finally:
            importlib.reload(config)

    def test_item3_env_example_and_gitignore(self):
        with open(os.path.join(BASE_DIR, ".env.example"), "r", encoding="utf-8") as f:
            env_ex = f.read()
        self.assertNotIn("lagosupdates2026", env_ex)
        for key in (
            "APP_BASE_URL",
            "LAGOS_TEST_MODE",
            "RATE_LIMIT_SUBMISSIONS_PER_HOUR",
            "FLW_SECRET_HASH",
            "FLW_BASE_URL",
            "FIREBASE_PROJECT_ID",
            "FIREBASE_API_KEY",
            "FIREBASE_AUTH_DOMAIN",
            "FIREBASE_APP_ID",
        ):
            self.assertIn(key, env_ex)

        with open(os.path.join(BASE_DIR, ".gitignore"), "r", encoding="utf-8") as f:
            gi_lines = [line.strip() for line in f.read().splitlines()]
        for rule in (".env", ".env.*", "!.env.example", "*.pem", "*.key", "*.sqlite", "*.sqlite3"):
            self.assertIn(rule, gi_lines)

    # --- Item 4: Firebase Auth verification hardening ---
    def test_item4_firebase_mock_token_gated_on_test_mode(self):
        with patch.dict(os.environ, {"LAGOS_TEST_MODE": "0", "FIREBASE_PROJECT_ID": "lagos-updates"}):
            with patch("urllib.request.urlopen", side_effect=RuntimeError("should not accept mock")) as _:
                self.assertIsNone(verify_firebase_token("mock_token_u1:u1@example.com:User"))
                self.assertIsNone(verify_firebase_token("mock_supabase_u1:u1@example.com:User"))

        with patch.dict(os.environ, {"LAGOS_TEST_MODE": "1"}):
            decoded = verify_firebase_token("mock_token_u1:u1@example.com:User")
            self.assertIsNotNone(decoded)
            self.assertEqual(decoded["uid"], "u1")
            self.assertEqual(decoded["email"], "u1@example.com")
            self.assertTrue(decoded["email_verified"])

    def test_item4_firebase_live_tokeninfo_strict_claims(self):
        future_exp = str(int(time.time()) + 3600)
        valid_payload = {
            "sub": "fb_uid_1",
            "aud": "lagos-updates",
            "iss": "https://securetoken.google.com/lagos-updates",
            "exp": future_exp,
            "email": "verified@lagos.ng",
            "email_verified": "true",
            "name": "Lagos User",
            "picture": "https://example.com/pic.jpg",
        }

        # Missing/empty FIREBASE_PROJECT_ID -> fail closed
        with patch.dict(os.environ, {"LAGOS_TEST_MODE": "0", "FIREBASE_PROJECT_ID": ""}):
            with patch("urllib.request.urlopen", return_value=_mock_urlopen_json(valid_payload)):
                self.assertIsNone(verify_firebase_token("live-jwt"))

        with patch.dict(os.environ, {"LAGOS_TEST_MODE": "0", "FIREBASE_PROJECT_ID": "lagos-updates"}):
            # Valid token succeeds
            with patch("urllib.request.urlopen", return_value=_mock_urlopen_json(valid_payload)):
                res = verify_firebase_token("live-jwt")
                self.assertIsNotNone(res)
                self.assertEqual(res["uid"], "fb_uid_1")
                self.assertEqual(res["email"], "verified@lagos.ng")
                self.assertTrue(res["email_verified"])

            # Mismatched aud (even with spoofed firebase.project_id) rejected
            bad_aud = dict(valid_payload, aud="other-app", firebase={"project_id": "lagos-updates"})
            with patch("urllib.request.urlopen", return_value=_mock_urlopen_json(bad_aud)):
                self.assertIsNone(verify_firebase_token("live-jwt"))

            # Mismatched iss rejected
            bad_iss = dict(valid_payload, iss="https://accounts.google.com")
            with patch("urllib.request.urlopen", return_value=_mock_urlopen_json(bad_iss)):
                self.assertIsNone(verify_firebase_token("live-jwt"))

            # Expired exp (both int and string) rejected
            for expired_val in (1000, "1000", "not-an-int"):
                bad_exp = dict(valid_payload, exp=expired_val)
                with patch("urllib.request.urlopen", return_value=_mock_urlopen_json(bad_exp)):
                    self.assertIsNone(verify_firebase_token("live-jwt"))

            # Unverified or empty email rejected
            for bad_ev in (False, "false", None, ""):
                bad_payload = dict(valid_payload, email_verified=bad_ev)
                with patch("urllib.request.urlopen", return_value=_mock_urlopen_json(bad_payload)):
                    self.assertIsNone(verify_firebase_token("live-jwt"))

            no_email = dict(valid_payload, email="   ")
            with patch("urllib.request.urlopen", return_value=_mock_urlopen_json(no_email)):
                self.assertIsNone(verify_firebase_token("live-jwt"))

    # --- Item 5: Supabase Schema & RLS Parity ---
    def test_item5_supabase_schema_rls_lockdown_and_parity(self):
        schema_path = os.path.join(BASE_DIR, "data", "supabase_schema.sql")
        gen_path = os.path.join(BASE_DIR, "scripts", "generate_supabase_sql.py")
        with open(schema_path, "r", encoding="utf-8") as f:
            sql = f.read()
        with open(gen_path, "r", encoding="utf-8") as f:
            gen_src = f.read()

        # Portable path in generator
        self.assertNotIn(r"C:\Users\sk", gen_src)

        # Missing 4 columns present in CREATE TABLE and ALTER TABLE
        for col in ("payment_tx_ref", "payment_amount"):
            self.assertIn(col, sql)
        self.assertIn("ALTER TABLE public.submissions ADD COLUMN IF NOT EXISTS payment_tx_ref", sql)
        self.assertIn("ALTER TABLE public.submissions ADD COLUMN IF NOT EXISTS payment_amount", sql)
        self.assertIn("ALTER TABLE public.listing_requests ADD COLUMN IF NOT EXISTS payment_status", sql)
        self.assertIn("ALTER TABLE public.listing_requests ADD COLUMN IF NOT EXISTS payment_tx_ref", sql)

        # RLS enabled on all 10 tables
        all_tables = [
            "listings", "submissions", "listing_requests", "users", "vendor_profiles",
            "vendors", "sessions", "review_subscribers", "reviews", "payments",
        ]
        for tbl in all_tables:
            self.assertIn(f"ALTER TABLE public.{tbl} ENABLE ROW LEVEL SECURITY;", sql)
            self.assertIn(f'DROP POLICY IF EXISTS "Service role full access on {tbl}" ON public.{tbl};', sql)
            self.assertRegex(
                sql,
                rf'CREATE POLICY "Service role full access on {tbl}"\s+ON public\.{tbl} FOR ALL TO service_role\s+USING \(true\) WITH CHECK \(true\);',
            )

        # Public SELECT-only policies with integer is_active = 1 and status = 'approved'
        self.assertIn('DROP POLICY IF EXISTS "Allow public read on listings" ON public.listings;', sql)
        self.assertRegex(
            sql,
            r'CREATE POLICY "Allow public read on active listings"\s+ON public\.listings FOR SELECT TO anon, authenticated\s+USING \(is_active = 1\);',
        )
        self.assertNotIn("is_active = true", sql.lower())
        self.assertRegex(
            sql,
            r'CREATE POLICY "Allow public read on approved reviews"\s+ON public\.reviews FOR SELECT TO anon, authenticated\s+USING \(status = \'approved\'\);',
        )

        # Verify no anon/authenticated policies exist on private tables or write operations
        policy_blocks = re.findall(r"CREATE POLICY .*?;", sql, flags=re.DOTALL)
        self.assertEqual(len(policy_blocks), 12)
        anon_policies = [p for p in policy_blocks if "TO anon" in p or "authenticated" in p]
        self.assertEqual(len(anon_policies), 2)
        for p in anon_policies:
            self.assertIn("FOR SELECT TO anon, authenticated", p)

        # Parity check: running generate_supabase_sql.py reproduces exact same schema
        proc = subprocess.run(
            [sys.executable, gen_path],
            cwd=BASE_DIR,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(proc.returncode, 0)
        with open(schema_path, "r", encoding="utf-8") as f:
            regenerated = f.read()
        self.assertEqual(sql, regenerated)

    # --- Item 6: Supabase PostgREST client & JWT fail-closed ---
    def test_item6_supabase_client_headers_and_query_escaping(self):
        orig_url, orig_key = config.SUPABASE_URL, config.SUPABASE_KEY
        try:
            config.SUPABASE_URL = "https://example.supabase.co"
            config.SUPABASE_KEY = "test-key"
            with patch.dict(os.environ, {"LAGOS_TEST_MODE": "0"}):
                with patch("urllib.request.urlopen", return_value=_mock_urlopen_json([{"id": "1"}])) as m:
                    self.assertTrue(supabase_sync_listing({"id": "1"}))
                    req = m.call_args[0][0]
                    self.assertEqual(req.get_header("Prefer"), "resolution=merge-duplicates,return=representation")

                with patch("urllib.request.urlopen", return_value=_mock_urlopen_json([])) as m:
                    supabase_get_listings(category="a/b&c=d")
                    req = m.call_args[0][0]
                    self.assertIn("is_active=eq.1", req.full_url)
                    self.assertIn("order=promoted.desc,created_at.desc", req.full_url)
                    self.assertIn("category=eq.a%2Fb%26c%3Dd", req.full_url)

            config.SUPABASE_KEY = ""
            with patch.dict(os.environ, {"LAGOS_TEST_MODE": "0"}):
                header = base64.b64encode(b'{"alg":"HS256"}').decode().rstrip("=")
                payload = base64.b64encode(
                    json.dumps({"sub": "u1", "email": "u1@x.com", "exp": int(time.time()) + 3600}).encode()
                ).decode().rstrip("=")
                self.assertIsNone(verify_supabase_token(f"{header}.{payload}.sig"))
                self.assertIsNone(verify_supabase_token("mock_supabase_u1:u1@x.com:User"))
        finally:
            config.SUPABASE_URL, config.SUPABASE_KEY = orig_url, orig_key


if __name__ == "__main__":
    unittest.main()
