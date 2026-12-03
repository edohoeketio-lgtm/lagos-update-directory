"""
Tier 2 Opaque-Box E2E Tests: Boundary Value Analysis & Negative Security Testing.

Covers all 10 feature areas (>= 50 tests, >= 5 per area):
1. Public Directory & Filtering Boundaries (5)
2. Listing Detail & Views Boundaries (5)
3. Onboarding Submission & "Other" Category Boundaries (5)
4. Auth & Account Takeover Prevention (5)
5. Vendor Dashboard IDOR & Boundary (5)
6. Payments & Webhook Security (5)
7. Reviews & Moderation PII/Boundaries (5)
8. Admin Desk Security & Boundary (5)
9. Static Allowlist & LFI (5)
10. cPanel /directory Subpath WSGI Boundaries (5)
"""
from __future__ import annotations

import base64
import contextlib
import http.server
import io
import json
import os
import re
import sqlite3
import threading
import time
import unittest

from tests.e2e.harness import LagosTestEnvironment, _b64url


def _wait_for_email_log(
    env: LagosTestEnvironment,
    needle: str,
    timeout: float = 1.5,
    interval: float = 0.05,
) -> str:
    deadline = time.time() + timeout
    email_log = env.read_email_log()
    while needle not in email_log and time.time() < deadline:
        time.sleep(interval)
        email_log = env.read_email_log()
    return email_log


class _Tier2Base(unittest.TestCase):
    def setUp(self) -> None:
        self.env = LagosTestEnvironment().start()
        self.http = self.env.http
        self.wsgi = self.env.wsgi

    def tearDown(self) -> None:
        self.env.stop()

    def _create_approved_listing(
        self,
        email: str = "owner_t2@lagos.ng",
        business_name: str = "T2 Verified Spot",
        plan_tier: str = "verified",
    ) -> tuple[str, str, str]:
        token, _, reg_resp = self.env.register_vendor(email=email, business_name=business_name)
        self.assertEqual(reg_resp.status, 201)
        sub_resp = self.http.post(
            "/api/submissions",
            json_body=self.env.create_submission_payload(
                business_name=business_name,
                plan_tier=plan_tier,
                contact_email=email,
            ),
            headers=self.env.vendor_headers(token),
        )
        self.assertEqual(sub_resp.status, 201)
        sub_id = (sub_resp.data or {}).get("submission_id", "")
        featured_flag = "1" if plan_tier != "verified" else "0"
        app_resp = self.http.post(
            f"/api/admin/submissions/{sub_id}/approve?featured={featured_flag}",
            headers=self.env.admin_headers(),
        )
        self.assertEqual(app_resp.status, 200)
        return token, sub_id, (app_resp.data or {}).get("listing_id", "")


class TestTier2Boundaries(_Tier2Base):
    # ==================================================================
    # Area 1: Public Directory & Filtering Boundaries (5 tests)
    # ==================================================================

    def test_t2_1_1_paused_listing_excluded_from_list_and_detail(self):
        _, _, lid = self._create_approved_listing(email="pause_t2@lagos.ng", business_name="Paused Spot T2")
        pause_resp = self.http.post(f"/api/admin/listings/{lid}/toggle-active", headers=self.env.admin_headers())
        self.assertEqual(pause_resp.status, 200)
        self.assertFalse((pause_resp.data or {}).get("is_active"))

        pub_ids = [x.get("id") for x in (self.http.get("/api/listings").data or {}).get("listings", [])]
        self.assertNotIn(lid, pub_ids)
        self.assertEqual(self.http.get(f"/api/listings/{lid}").status, 404)

    def test_t2_1_2_expired_listing_excluded_from_public_queries(self):
        _, _, lid = self._create_approved_listing(email="exp_t2@lagos.ng", business_name="Expired Spot T2")
        conn = sqlite3.connect(self.env.db_path)
        try:
            conn.execute("UPDATE listings SET expires_at = '2020-01-01T00:00:00' WHERE id = ?", (lid,))
            conn.commit()
        finally:
            conn.close()

        pub_ids = [x.get("id") for x in (self.http.get("/api/listings").data or {}).get("listings", [])]
        self.assertNotIn(lid, pub_ids, "Expired listing must be excluded from public /api/listings")
        self.assertEqual(self.http.get(f"/api/listings/{lid}").status, 404)

    def test_t2_1_3_expired_featured_until_drops_promoted_status(self):
        _, _, lid = self._create_approved_listing(
            email="expfeat_t2@lagos.ng",
            business_name="Expired Featured Spot T2",
            plan_tier="featured",
        )
        conn = sqlite3.connect(self.env.db_path)
        try:
            conn.execute(
                "UPDATE listings SET promoted = 1, featured_until = '2020-01-01T00:00:00', expires_at = '2099-01-01T00:00:00' WHERE id = ?",
                (lid,),
            )
            conn.commit()
        finally:
            conn.close()

        detail_resp = self.http.get(f"/api/listings/{lid}")
        self.assertEqual(detail_resp.status, 200)
        self.assertFalse((detail_resp.data or {}).get("listing", {}).get("promoted"), "Expired featured_until must clear promoted")

        all_items = (self.http.get("/api/listings").data or {}).get("listings", [])
        match = next((x for x in all_items if x.get("id") == lid), None)
        self.assertIsNotNone(match)
        self.assertFalse(match.get("promoted"))

    def test_t2_1_4_sql_special_chars_and_xss_in_search_query_safe(self):
        for q in ("%", "_", "' OR 1=1 --", "<script>alert(1)</script>"):
            from urllib.parse import quote
            resp = self.http.get(f"/api/listings?q={quote(q)}")
            self.assertEqual(resp.status, 200, f"Query {q!r} caused status {resp.status}")
            data = resp.data or {}
            self.assertTrue(data.get("success"))
            self.assertIsInstance(data.get("listings"), list)

    def test_t2_1_5_empty_search_result_returns_zero_count(self):
        resp = self.http.get("/api/listings?q=zzzxxyyynonexistentlagos999")
        self.assertEqual(resp.status, 200)
        data = resp.data or {}
        self.assertEqual(data.get("count"), 0)
        self.assertEqual(data.get("listings"), [])

    # ==================================================================
    # Area 2: Listing Detail & Views Boundaries (5 tests)
    # ==================================================================

    def test_t2_2_1_get_nonexistent_listing_returns_404(self):
        resp = self.http.get("/api/listings/nonexistent-listing-id-9999")
        self.assertEqual(resp.status, 404)

    def test_t2_2_2_post_view_on_nonexistent_listing_returns_404(self):
        resp = self.http.post("/api/listings/nonexistent-listing-id-9999/view")
        self.assertEqual(resp.status, 404)

    def test_t2_2_3_post_view_on_paused_listing_returns_404(self):
        _, _, lid = self._create_approved_listing(email="pauseview@lagos.ng", business_name="Pause View Biz")
        self.assertEqual(self.http.post(f"/api/admin/listings/{lid}/toggle-active", headers=self.env.admin_headers()).status, 200)
        resp = self.http.post(f"/api/listings/{lid}/view")
        self.assertEqual(resp.status, 404)

    def test_t2_2_4_notify_reviews_rejects_empty_or_invalid_phone(self):
        r_empty = self.http.post("/api/listings/1/notify-reviews", json_body={"phone": ""})
        self.assertIn(r_empty.status, (400, 422))

        r_bad = self.http.post("/api/listings/1/notify-reviews", json_body={"phone": "abc"})
        self.assertIn(r_bad.status, (400, 422))

    def test_t2_2_5_listing_html_sanitizes_javascript_photo_url_and_drawer_css(self):
        listing_html = self.http.get("/listing.html").text
        self.assertIn("sanitizeUrl", listing_html)
        # Ensure photo_url goes through sanitizeUrl, not raw escapeHtml(r.photo_url)
        self.assertRegex(listing_html, r"sanitizeUrl\(\s*r\.photo_url")
        self.assertNotRegex(
            listing_html,
            r"@media\s*\(min-width:\s*769px\)\s*\{[^}]*\.drawer-header\s*\{\s*display:\s*none",
        )

    # ==================================================================
    # Area 3: Onboarding Submission & "Other" Category Boundaries (5 tests)
    # ==================================================================

    def test_t2_3_1_unauthenticated_and_honeypot_submissions_rejected(self):
        unauth = self.http.post("/api/submissions", json_body=self.env.create_submission_payload())
        self.assertEqual(unauth.status, 401)

        token, _, _ = self.env.register_vendor(email="hp@lagos.ng", business_name="Honeypot Biz")
        hp_resp = self.http.post(
            "/api/submissions",
            json_body=self.env.create_submission_payload(
                business_name="Spam Bot Spot",
                contact_email="hp@lagos.ng",
                website_url_hp="http://spam-bot.example.com",
            ),
            headers=self.env.vendor_headers(token),
        )
        self.assertEqual(hp_resp.status, 422)

    def test_t2_3_2_invalid_category_bare_other_rc_phone_email_desc_rejected(self):
        token, _, _ = self.env.register_vendor(email="val@lagos.ng", business_name="Val Biz")
        bad_cases = [
            {"category": "invalid-category-xyz"},
            {"category": "other"},
            {"category": "other:   "},
            {"rc_number": "AB"},
            {"whatsapp": "123"},
            {"contact_email": "not-an-email"},
            {"description": "Too short"},
        ]
        for override in bad_cases:
            payload = self.env.create_submission_payload(contact_email="val@lagos.ng", **override)
            resp = self.http.post("/api/submissions", json_body=payload, headers=self.env.vendor_headers(token))
            self.assertEqual(resp.status, 422, f"Expected 422 for {override}, got {resp.status}: {resp.text}")

    def test_t2_3_3_public_submission_endpoint_masks_pii(self):
        token, _, _ = self.env.register_vendor(email="secretvendor@lagos.ng", business_name="Masked PII Spot")
        sub_resp = self.http.post(
            "/api/submissions",
            json_body=self.env.create_submission_payload(
                business_name="Masked PII Spot",
                contact_email="secretvendor@lagos.ng",
                rc_number="RC 9988776",
                whatsapp="08039998877",
            ),
            headers=self.env.vendor_headers(token),
        )
        self.assertEqual(sub_resp.status, 201)
        sub_id = (sub_resp.data or {}).get("submission_id", "")

        pub = self.http.get(f"/api/submissions/{sub_id}/public")
        self.assertEqual(pub.status, 200)
        sub = (pub.data or {}).get("submission", {})
        self.assertNotEqual(sub.get("contact_email"), "secretvendor@lagos.ng")
        self.assertNotEqual(sub.get("rc_number"), "RC 9988776")
        self.assertNotIn("08039998877", json.dumps(sub))
        self.assertNotIn("8039998877", json.dumps(sub))

    def test_t2_3_4_duplicate_5min_window_vs_post_rejection_resubmission(self):
        token, _, _ = self.env.register_vendor(email="dup@lagos.ng", business_name="Dup Check Spot")
        payload = self.env.create_submission_payload(business_name="Dup Check Spot", contact_email="dup@lagos.ng")

        r1 = self.http.post("/api/submissions", json_body=payload, headers=self.env.vendor_headers(token))
        self.assertEqual(r1.status, 201)
        sub1 = (r1.data or {}).get("submission_id", "")

        r2 = self.http.post("/api/submissions", json_body=payload, headers=self.env.vendor_headers(token))
        self.assertEqual(r2.status, 200)
        self.assertTrue((r2.data or {}).get("already_submitted"))
        self.assertEqual((r2.data or {}).get("submission_id"), sub1)

        # Reject sub1, then immediate re-submission must succeed with new ID
        self.assertEqual(
            self.http.post(
                f"/api/admin/submissions/{sub1}/reject",
                json_body={"reason": "Fix CAC number"},
                headers=self.env.admin_headers(),
            ).status,
            200,
        )
        r3 = self.http.post("/api/submissions", json_body=payload, headers=self.env.vendor_headers(token))
        self.assertEqual(r3.status, 201, f"Post-rejection re-submission blocked: {r3.text}")
        self.assertNotEqual((r3.data or {}).get("submission_id"), sub1)

    def test_t2_3_5_submission_rate_limit_enforced_after_validation(self):
        token, _, _ = self.env.register_vendor(email="rl@lagos.ng", business_name="RL Biz")

        # Send invalid payloads first; rate limit should only count valid/authenticated quota or still allow valid burst up to limit=10
        for i in range(3):
            bad_resp = self.http.post(
                "/api/submissions",
                json_body=self.env.create_submission_payload(business_name="X", description="short", contact_email="rl@lagos.ng"),
                headers=self.env.vendor_headers(token),
            )
            self.assertEqual(bad_resp.status, 422)

        # Now send 10 valid submissions -> all 10 must succeed (meaning the 3 invalid 422s did NOT consume quota), 11th -> 429
        for i in range(10):
            ok_resp = self.http.post(
                "/api/submissions",
                json_body=self.env.create_submission_payload(business_name=f"RL Valid Biz {i}", contact_email="rl@lagos.ng"),
                headers=self.env.vendor_headers(token),
            )
            self.assertEqual(ok_resp.status, 201, f"Valid submission #{i+1} unexpectedly failed: {ok_resp.status} {ok_resp.text}")

        over_resp = self.http.post(
            "/api/submissions",
            json_body=self.env.create_submission_payload(business_name="RL Valid Biz 11", contact_email="rl@lagos.ng"),
            headers=self.env.vendor_headers(token),
        )
        self.assertEqual(over_resp.status, 429)

    # ==================================================================
    # Area 4: Auth & Account Takeover Prevention (5 tests)
    # ==================================================================

    def test_t2_4_1_query_string_user_tokens_rejected(self):
        token, _, _ = self.env.register_vendor(email="qtok@lagos.ng", business_name="Query Token Biz")
        for param in ("token", "session_token", "vendor_token", "access_token"):
            r1 = self.http.get(f"/api/vendor/me?{param}={token}")
            r2 = self.http.get(f"/api/auth/me?{param}={token}")
            self.assertEqual(r1.status, 401, f"?{param}= should be rejected on /api/vendor/me")
            self.assertEqual(r2.status, 401, f"?{param}= should be rejected on /api/auth/me")

    def test_t2_4_2_auth_verify_rejects_body_email_fallback_on_bad_token(self):
        resp = self.http.post(
            "/api/auth/verify",
            json_body={"id_token": "totally_invalid_token", "email": "victim@lagos.ng", "display_name": "Attacker"},
        )
        self.assertEqual(resp.status, 401)

    def test_t2_4_3_firebase_wrong_aud_iss_unverified_and_email_takeover_blocked(self):
        """Reject invalid Supabase JWT vectors (no_sub, bad iss, expired exp, empty email) and block email takeover."""
        # First create legitimate user with email shared@lagos.ng and uid legit_uid_1
        legit_tok = self.env.mock_firebase_token(uid="legit_uid_1", email="shared@lagos.ng", name="Legit User")
        r_legit = self.http.post("/api/auth/verify", json_body={"id_token": legit_tok})
        self.assertEqual(r_legit.status, 200)
        legit_user_id = (r_legit.data or {}).get("user", {}).get("id")

        # Invalid Supabase JWT vectors: missing sub (no_sub), bad iss, expired exp, empty email -> must return 401
        header_b64 = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode("utf-8"))
        no_sub_payload = _b64url(
            json.dumps(
                {
                    "email": "x@lagos.ng",
                    "aud": "authenticated",
                    "role": "authenticated",
                    "iss": "https://wpfyfommvhopjvwdzjsf.supabase.co/auth/v1",
                    "exp": int(time.time()) + 3600,
                }
            ).encode("utf-8")
        )
        bad_jwts = [
            f"{header_b64}.{no_sub_payload}.mock_signature",
            self.env.mock_supabase_jwt(sub="s2", email="x@lagos.ng", iss="https://evil.attacker.com/oauth"),
            self.env.mock_supabase_jwt(sub="s3", email="x@lagos.ng", exp_offset=-3600),
            self.env.mock_supabase_jwt(sub="s4", email=""),
        ]
        for bad_jwt in bad_jwts:
            r_bad = self.http.post("/api/auth/verify", json_body={"id_token": bad_jwt})
            self.assertEqual(r_bad.status, 401, f"Bad JWT should be rejected: {r_bad.text}")

        # Email takeover attempt: different uid claiming the same email via mock token.
        # Must be rejected with 401/403/409 (never 200, as duplicate-email rows hijack LOWER(email) vendor queries)
        # and must preserve users.firebase_uid == "legit_uid_1" with COUNT(*) == 1 for shared@lagos.ng.
        attacker_tok = self.env.mock_firebase_token(uid="attacker_uid_2", email="shared@lagos.ng", name="Attacker")
        r_att = self.http.post("/api/auth/verify", json_body={"id_token": attacker_tok})
        self.assertIn(
            r_att.status,
            (401, 403, 409),
            f"Email takeover must be rejected (401/403/409), got status={r_att.status}: {r_att.text}",
        )
        conn = sqlite3.connect(self.env.db_path)
        try:
            row = conn.execute("SELECT id, firebase_uid FROM users WHERE id = ?", (legit_user_id,)).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row[1], "legit_uid_1", "upsert_user hijacked existing user's firebase_uid!")
            count_row = conn.execute(
                "SELECT COUNT(*) FROM users WHERE LOWER(email) = LOWER(?)",
                ("shared@lagos.ng",),
            ).fetchone()
            self.assertEqual(count_row[0], 1, "Duplicate user row created for shared@lagos.ng!")
        finally:
            conn.close()

    def test_t2_4_4_vendor_register_rejects_weak_inputs(self):
        cases = [
            {"email": "bad-email", "password": "Password123!", "business_name": "Valid Biz", "rc_number": "RC 1849201"},
            {"email": "ok1@lagos.ng", "password": "123", "business_name": "Valid Biz", "rc_number": "RC 1849201"},
            {"email": "ok2@lagos.ng", "password": "Password123!", "business_name": "Valid Biz", "rc_number": "INVALID"},
        ]
        for body in cases:
            resp = self.http.post("/api/vendor/register", json_body=body)
            self.assertIn(resp.status, (400, 422), f"Expected 400/422 for {body}, got {resp.status}")

    def test_t2_4_5_vendor_login_generic_anti_enumeration_error(self):
        self.env.register_vendor(email="real_user@lagos.ng", password="RealPassword123!", business_name="Real Biz")
        r_unknown = self.http.post("/api/vendor/login", json_body={"email": "nobody@lagos.ng", "password": "RealPassword123!"})
        r_wrongpw = self.http.post("/api/vendor/login", json_body={"email": "real_user@lagos.ng", "password": "WrongPassword!"})
        self.assertEqual(r_unknown.status, 401)
        self.assertEqual(r_wrongpw.status, 401)
        self.assertEqual(
            (r_unknown.data or {}).get("error"),
            (r_wrongpw.data or {}).get("error"),
            "Login error messages must be identical to prevent email enumeration",
        )

    # ==================================================================
    # Area 5: Vendor Dashboard IDOR & Boundary (5 tests)
    # ==================================================================

    def test_t2_5_1_cross_vendor_idor_blocked_on_all_mutation_routes(self):
        _, _, lid_a = self._create_approved_listing(email="owner_a@lagos.ng", business_name="Owner A Hotel")
        tok_b, _, _ = self.env.register_vendor(email="attacker_b@lagos.ng", business_name="Attacker B")

        for route, payload in (
            (f"/api/vendor/listings/{lid_a}/request-edit", {"name": "Hijacked Name"}),
            (f"/api/vendor/listings/{lid_a}/request-delete", {"reason": "Hijack delete"}),
            (f"/api/vendor/listings/{lid_a}/renew", {}),
            (f"/api/vendor/listings/{lid_a}/boost", {"duration": "1_week"}),
        ):
            resp = self.http.post(route, json_body=payload, headers=self.env.vendor_headers(tok_b))
            self.assertEqual(resp.status, 403, f"Cross-vendor IDOR succeeded on {route}: {resp.status} {resp.text}")

    def test_t2_5_2_name_collision_spy_attack_cannot_view_other_listing(self):
        self._create_approved_listing(email="real_wb@lagos.ng", business_name="The Wheatbaker Hotel")
        spy_tok, _, _ = self.env.register_vendor(email="spy_wb@lagos.ng", business_name="The Wheatbaker Hotel")

        spy_listings = (self.http.get("/api/vendor/listings", headers=self.env.vendor_headers(spy_tok)).data or {}).get("listings", [])
        self.assertEqual(spy_listings, [], "Name-collision spy vendor saw another vendor's listings!")

    def test_t2_5_3_missing_listing_returns_404_on_vendor_actions(self):
        tok, _, _ = self.env.register_vendor(email="missing_act@lagos.ng", business_name="Missing Act Biz")
        for route, payload in (
            ("/api/vendor/listings/nonexistent-id-404/request-edit", {"name": "New Name"}),
            ("/api/vendor/listings/nonexistent-id-404/request-delete", {"reason": "Gone"}),
            ("/api/vendor/listings/nonexistent-id-404/renew", {}),
            ("/api/vendor/listings/nonexistent-id-404/boost", {"duration": "1_week"}),
        ):
            resp = self.http.post(route, json_body=payload, headers=self.env.vendor_headers(tok))
            self.assertEqual(resp.status, 404, f"Expected 404 on {route}, got {resp.status}")

    def test_t2_5_4_edit_request_xss_sanitized_and_vendor_html_safe(self):
        tok, _, lid = self._create_approved_listing(email="xss_edit@lagos.ng", business_name="Clean Before Edit")
        req_resp = self.http.post(
            f"/api/vendor/listings/{lid}/request-edit",
            json_body={
                "name": '<script>alert("xss")</script>Clean Name',
                "description": '<img src=x onerror=alert(1)>Updated description for Lagos guests.',
            },
            headers=self.env.vendor_headers(tok),
        )
        self.assertEqual(req_resp.status, 200)
        req_id = (req_resp.data or {}).get("request_id", "")
        self.assertEqual(self.http.post(f"/api/admin/requests/{req_id}/approve", headers=self.env.admin_headers()).status, 200)

        detail = (self.http.get(f"/api/listings/{lid}").data or {}).get("listing", {})
        self.assertNotIn("<script>", detail.get("name", ""))
        self.assertNotIn("<img", detail.get("description", ""))

        vendor_html = self.http.get("/vendor.html").text
        self.assertIn("function escapeHtml", vendor_html)
        self.assertNotIn('onclick="openBoostModal(', vendor_html)

    def test_t2_5_5_double_approval_of_listing_request_is_idempotent_or_rejected(self):
        tok, _, lid = self._create_approved_listing(email="dbl_req@lagos.ng", business_name="Double Req Spot")
        req_resp = self.http.post(
            f"/api/vendor/listings/{lid}/boost",
            json_body={"duration": "1_week"},
            headers=self.env.vendor_headers(tok),
        )
        req_id = (req_resp.data or {}).get("request_id", "")

        first = self.http.post(f"/api/admin/requests/{req_id}/approve", headers=self.env.admin_headers())
        self.assertEqual(first.status, 200)
        feat_after_first = (self.http.get(f"/api/listings/{lid}").data or {}).get("listing", {}).get("featuredUntil")

        second = self.http.post(f"/api/admin/requests/{req_id}/approve", headers=self.env.admin_headers())
        self.assertIn(second.status, (400, 409), f"Second approval should be rejected, got {second.status}")
        feat_after_second = (self.http.get(f"/api/listings/{lid}").data or {}).get("listing", {}).get("featuredUntil")
        self.assertEqual(feat_after_first, feat_after_second)

    # ==================================================================
    # Area 6: Payments & Webhook Security (shared-env tests)
    # ==================================================================

    def test_t2_6_3_webhook_handles_null_meta_and_null_customer_safely(self):
        resp = self.http.post(
            "/api/payments/webhook",
            json_body={
                "event": "charge.completed",
                "data": {
                    "id": 771122,
                    "tx_ref": "tx_null_meta_1",
                    "flw_ref": "FLW_NULL_1",
                    "amount": 30000,
                    "currency": "NGN",
                    "status": "successful",
                    "meta": None,
                    "customer": None,
                },
            },
            headers=self.env.webhook_headers(),
        )
        self.assertEqual(resp.status, 200, f"Null meta/customer crashed webhook: {resp.status} {resp.text}")

    def test_t2_6_4_intent_rejects_invalid_type_duration_unauth_and_idor(self):
        tok_a, _, lid_a = self._create_approved_listing(email="int_a@lagos.ng", business_name="Intent A")
        tok_b, _, _ = self.env.register_vendor(email="int_b@lagos.ng", business_name="Intent B")

        unauth = self.http.post("/api/payments/intent", json_body={"payment_type": "boost", "target_id": lid_a, "duration": "1_week"})
        self.assertEqual(unauth.status, 401)

        idor = self.http.post(
            "/api/payments/intent",
            json_body={"payment_type": "boost", "target_id": lid_a, "duration": "1_week"},
            headers=self.env.vendor_headers(tok_b),
        )
        self.assertEqual(idor.status, 403)

        bad_dur = self.http.post(
            "/api/payments/intent",
            json_body={"payment_type": "boost", "target_id": lid_a, "duration": "99_years"},
            headers=self.env.vendor_headers(tok_a),
        )
        self.assertIn(bad_dur.status, (400, 422))

        bad_type = self.http.post(
            "/api/payments/intent",
            json_body={"payment_type": "hack", "target_id": lid_a},
            headers=self.env.vendor_headers(tok_a),
        )
        self.assertIn(bad_type.status, (400, 422))

    def test_t2_6_6_verify_cross_target_or_cross_type_mismatch(self):
        tok, _, _ = self.env.register_vendor(email="cross_pay@lagos.ng", business_name="Cross Pay Biz")
        sub1 = (
            self.http.post(
                "/api/submissions",
                json_body=self.env.create_submission_payload(business_name="Cross Pay One", plan_tier="verified", contact_email="cross_pay@lagos.ng"),
                headers=self.env.vendor_headers(tok),
            ).data
            or {}
        ).get("submission_id", "")
        sub2 = (
            self.http.post(
                "/api/submissions",
                json_body=self.env.create_submission_payload(business_name="Cross Pay Two", plan_tier="featured", contact_email="cross_pay@lagos.ng"),
                headers=self.env.vendor_headers(tok),
            ).data
            or {}
        ).get("submission_id", "")
        self.assertEqual(self.http.post(f"/api/admin/submissions/{sub1}/accept", headers=self.env.admin_headers()).status, 200)
        self.assertEqual(self.http.post(f"/api/admin/submissions/{sub2}/accept", headers=self.env.admin_headers()).status, 200)

        intent_resp = self.http.post(
            "/api/payments/intent",
            json_body={"payment_type": "submission", "target_id": sub1},
            headers=self.env.vendor_headers(tok),
        )
        self.assertIn(intent_resp.status, (200, 201))
        tx_ref = (intent_resp.data or {}).get("tx_ref", "")

        cross_target = self.http.post(
            "/api/payments/verify",
            json_body={
                "transaction_id": "mock_cross_target_1",
                "tx_ref": tx_ref,
                "payment_type": "submission",
                "target_id": sub2,
            },
            headers=self.env.vendor_headers(tok),
        )
        self.assertIn(cross_target.status, (400, 403), f"Cross-target tx_ref accepted: {cross_target.status} {cross_target.text}")

        cross_type = self.http.post(
            "/api/payments/verify",
            json_body={
                "transaction_id": "mock_cross_type_1",
                "tx_ref": tx_ref,
                "payment_type": "boost",
                "target_id": sub1,
            },
            headers=self.env.vendor_headers(tok),
        )
        self.assertIn(cross_type.status, (400, 403), f"Cross-type tx_ref accepted: {cross_type.status} {cross_type.text}")

        self.assertEqual((self.http.get("/api/listings?q=Cross%20Pay%20Two").data or {}).get("listings"), [])

    # ==================================================================
    # Area 7: Reviews & Moderation PII/Boundaries (5 tests)
    # ==================================================================

    def test_t2_7_1_unauthenticated_review_post_returns_401(self):
        resp = self.http.post("/api/reviews", json_body={"listing_id": "1", "star_rating": 5, "comment": "Great place!"})
        self.assertEqual(resp.status, 401)

    def test_t2_7_2_invalid_rating_short_comment_or_missing_listing_rejected(self):
        tok, _, _ = self.env.register_vendor(email="rev_val@lagos.ng", business_name="Rev Val")
        for payload in (
            {"listing_id": "1", "star_rating": 0, "comment": "Valid comment length"},
            {"listing_id": "1", "star_rating": 6, "comment": "Valid comment length"},
            {"listing_id": "1", "star_rating": "abc", "comment": "Valid comment length"},
            {"listing_id": "1", "star_rating": 5, "comment": "hi"},
            {"listing_id": "nonexistent-listing-xyz", "star_rating": 5, "comment": "Valid comment length"},
        ):
            resp = self.http.post("/api/reviews", json_body=payload, headers=self.env.vendor_headers(tok))
            self.assertIn(resp.status, (404, 422), f"Expected 404/422 for {payload}, got {resp.status}")

    def test_t2_7_3_public_reviews_strip_email_pii(self):
        id_tok = self.env.mock_firebase_token(uid="pii_rev_1", email="private.reviewer@lagos.ng", name="Private Reviewer")
        sess = (self.http.post("/api/auth/verify", json_body={"id_token": id_tok}).data or {}).get("session_token", "")
        rev_id = (
            self.http.post(
                "/api/reviews",
                json_body={"listing_id": "1", "star_rating": 5, "comment": "Lovely hotel suite and courteous staff."},
                headers=self.env.vendor_headers(sess),
            ).data
            or {}
        ).get("review", {}).get("id", "")
        self.assertEqual(self.http.post(f"/api/admin/reviews/{rev_id}/approve", headers=self.env.admin_headers()).status, 200)

        pub = self.http.get("/api/listings/1/reviews").data or {}
        reviews = pub.get("reviews", [])
        self.assertEqual(len(reviews), 1)
        self.assertNotIn("email", reviews[0], "Public review leaked reviewer email PII!")
        self.assertNotIn("user_email", reviews[0])
        self.assertNotIn("private.reviewer@lagos.ng", json.dumps(reviews[0]))

    def test_t2_7_4_xss_in_review_comment_sanitized_or_escaped(self):
        tok, _, _ = self.env.register_vendor(email="xss_rev@lagos.ng", business_name="XSS Reviewer")
        rev_id = (
            self.http.post(
                "/api/reviews",
                json_body={"listing_id": "1", "star_rating": 5, "comment": "<script>alert('xss')</script>Lovely atmosphere."},
                headers=self.env.vendor_headers(tok),
            ).data
            or {}
        ).get("review", {}).get("id", "")
        self.http.post(f"/api/admin/reviews/{rev_id}/approve", headers=self.env.admin_headers())

        reviews = (self.http.get("/api/listings/1/reviews").data or {}).get("reviews", [])
        self.assertGreater(len(reviews), 0, "Approved review missing from public reviews")
        comment = reviews[0].get("comment", "")
        self.assertNotIn("<script>", comment)

    def test_t2_7_5_missing_review_moderation_returns_404(self):
        r_app = self.http.post("/api/admin/reviews/nonexistent-rev-99/approve", headers=self.env.admin_headers())
        r_rej = self.http.post("/api/admin/reviews/nonexistent-rev-99/reject", headers=self.env.admin_headers())
        self.assertEqual(r_app.status, 404)
        self.assertEqual(r_rej.status, 404)

    # ==================================================================
    # Area 8: Admin Desk Security & Boundary (shared-env tests)
    # ==================================================================

    def test_t2_8_1_query_param_admin_key_rejected(self):
        resp = self.http.get(f"/api/admin/metrics?admin_key={self.env.admin_passkey}")
        self.assertEqual(resp.status, 401, "Query-string ?admin_key= must be rejected")

    def test_t2_8_3_admin_auth_brute_force_triggers_429(self):
        statuses = []
        for _ in range(25):
            resp = self.http.get("/api/admin/metrics", headers={"X-Admin-Key": "wrong-guess"})
            statuses.append(resp.status)
            if resp.status == 429:
                break
        self.assertIn(429, statuses, f"Expected 429 brute-force throttle, got statuses: {set(statuses)}")

    def test_t2_8_4_malformed_admin_params_return_400_or_404_never_500(self):
        r1 = self.http.post("/api/admin/listings/1/boost?days=notanint", headers=self.env.admin_headers())
        r2 = self.http.post("/api/admin/listings/nonexistent-999/boost?days=7", headers=self.env.admin_headers())
        r3 = self.http.post("/api/admin/submissions//accept", headers=self.env.admin_headers())
        for r in (r1, r2, r3):
            self.assertIn(r.status, (400, 404, 422), f"Expected 400/404/422, got {r.status}: {r.text}")

    def test_t2_8_5_admin_html_escapes_dynamic_fields_and_avoids_inline_onclick(self):
        admin_html = self.http.get("/admin.html").text
        self.assertIn("escapeHtml", admin_html)
        self.assertIn("sanitizeUrl", admin_html)
        # Ensure dynamic submission/request/listing templates do not embed raw inline onclick="${...}"
        self.assertNotRegex(admin_html, r'onclick="[^"]*\$\{')

    def test_t2_8_6_double_approve_submission_is_idempotent(self):
        tok, _, _ = self.env.register_vendor(email="dblapp@lagos.ng", business_name="Double Approve Spot")
        sub_id = (
            self.http.post(
                "/api/submissions",
                json_body=self.env.create_submission_payload(business_name="Double Approve Spot", contact_email="dblapp@lagos.ng"),
                headers=self.env.vendor_headers(tok),
            ).data
            or {}
        ).get("submission_id", "")
        self.assertTrue(sub_id)

        first = self.http.post(f"/api/admin/submissions/{sub_id}/approve", headers=self.env.admin_headers())
        self.assertEqual(first.status, 200)
        lid1 = (first.data or {}).get("listing_id", "")
        self.assertTrue(lid1)

        second = self.http.post(f"/api/admin/submissions/{sub_id}/approve", headers=self.env.admin_headers())
        self.assertIn(second.status, (200, 400, 409))
        if second.status == 200 and (second.data or {}).get("listing_id"):
            self.assertEqual((second.data or {}).get("listing_id"), lid1)

        live = (self.http.get("/api/listings?q=Double%20Approve%20Spot").data or {}).get("listings", [])
        self.assertEqual(len(live), 1, f"Double approve created duplicate listings: {live}")
        conn = sqlite3.connect(self.env.db_path)
        try:
            rows = conn.execute(
                "SELECT id, name FROM listings WHERE LOWER(name) = 'double approve spot'"
            ).fetchall()
            self.assertEqual(len(rows), 1, f"Duplicate DB listing rows created: {rows}")
        finally:
            conn.close()

    def test_t2_8_7_accept_blocks_already_paid_or_approved(self):
        tok, _, _ = self.env.register_vendor(email="accblk@lagos.ng", business_name="Already Approved Biz")
        sub_approved = (
            self.http.post(
                "/api/submissions",
                json_body=self.env.create_submission_payload(business_name="Already Approved Biz", contact_email="accblk@lagos.ng"),
                headers=self.env.vendor_headers(tok),
            ).data
            or {}
        ).get("submission_id", "")
        self.assertEqual(self.http.post(f"/api/admin/submissions/{sub_approved}/approve", headers=self.env.admin_headers()).status, 200)

        r_acc_approved = self.http.post(f"/api/admin/submissions/{sub_approved}/accept", headers=self.env.admin_headers())
        self.assertIn(r_acc_approved.status, (400, 409), f"/accept succeeded on approved submission: {r_acc_approved.status}")

        sub_paid = (
            self.http.post(
                "/api/submissions",
                json_body=self.env.create_submission_payload(business_name="Already Paid Biz", contact_email="accblk@lagos.ng"),
                headers=self.env.vendor_headers(tok),
            ).data
            or {}
        ).get("submission_id", "")
        self.assertEqual(self.http.post(f"/api/admin/submissions/{sub_paid}/accept", headers=self.env.admin_headers()).status, 200)
        _, ver_resp = self.env.create_payment_intent_and_verify(tok, "submission", sub_paid)
        self.assertEqual(ver_resp.status, 200)

        r_acc_paid = self.http.post(f"/api/admin/submissions/{sub_paid}/accept", headers=self.env.admin_headers())
        self.assertIn(r_acc_paid.status, (400, 409), f"/accept succeeded on paid submission: {r_acc_paid.status}")

    # ==================================================================
    # Area 9: Static Allowlist & LFI (5 tests)
    # ==================================================================

    def test_t2_9_1_dot_env_returns_403(self):
        self.assertEqual(self.http.get("/.env").status, 403)

    def test_t2_9_2_encoded_and_dotdot_traversal_to_env_returns_403(self):
        for raw_path in ("/%2eenv", "/%2e%2e/.env", "/img/../.env", "/css/../server/config.py"):
            resp = self.http.get(raw_path)
            self.assertEqual(resp.status, 403, f"LFI bypass on {raw_path}: returned {resp.status}")

    def test_t2_9_3_spoofed_forwarded_uri_cannot_bypass_env_block(self):
        resp = self.http.get(
            "/.env",
            headers={"X-Forwarded-Uri": "/index.html", "X-Matched-Path": "/index.html"},
        )
        self.assertEqual(resp.status, 403, "X-Forwarded-Uri spoof bypassed /.env protection!")

    def test_t2_9_4_sensitive_files_and_directory_listings_blocked(self):
        for path in ("/data/directory.db", "/server/app.py", "/tests/test_api.py", "/scripts/generate_supabase_sql.py", "/scripts/", "/img/"):
            resp = self.http.get(path)
            self.assertEqual(resp.status, 403, f"Protected path {path} returned {resp.status}")

    def test_t2_9_5_uploads_traversal_non_image_extension_and_fake_png_rejected(self):
        self.assertIn(self.http.get("/uploads/../../.env").status, (403, 404))
        assert self.env.upload_dir is not None
        (self.env.upload_dir / "evil.html").write_text("<script>alert(1)</script>", encoding="utf-8")
        self.assertIn(self.http.get("/uploads/evil.html").status, (403, 404))
        self.assertEqual(self.http.get("/uploads/nonexistent_file_999.png").status, 404)

        token, _, _ = self.env.register_vendor(email="fakepng@lagos.ng", business_name="Fake PNG Spot")
        fake_b64 = "data:image/png;base64," + base64.b64encode(b"<script>alert(1)</script>").decode("ascii")
        resp = self.http.post(
            "/api/submissions",
            json_body=self.env.create_submission_payload(
                business_name="Fake PNG Spot",
                contact_email="fakepng@lagos.ng",
                photos=[fake_b64],
            ),
            headers=self.env.vendor_headers(token),
        )
        self.assertEqual(resp.status, 201)
        self.assertEqual((resp.data or {}).get("photos_count"), 0)

    # ==================================================================
    # Area 10: cPanel /directory Subpath WSGI Boundaries (5 tests)
    # ==================================================================

    def test_t2_10_1_malicious_script_name_xss_sanitized(self):
        evil_script = '/directory"<script>alert(1)</script>'
        resp = self.wsgi.get("/", script_name=evil_script)
        self.assertIn(resp.status, (200, 400, 403))
        self.assertNotIn("<script>alert(1)</script>", resp.text)

        breakout_script = '/directory";alert(1);//'
        resp_js = self.wsgi.get("/", script_name=breakout_script)
        self.assertIn(resp_js.status, (200, 400, 403))
        self.assertNotIn('";alert(1);//', resp_js.text)
        self.assertNotRegex(resp_js.text, r'window\.__APP_BASE__\s*=\s*"[^"]*";alert\(1\)')

    def test_t2_10_2_subpath_env_access_returns_403(self):
        resp = self.wsgi.get("/directory/.env", script_name="/directory")
        self.assertEqual(resp.status, 403)

    def test_t2_10_3_subpath_without_trailing_slash_redirects_301(self):
        resp = self.wsgi.get("/directory", script_name="/directory")
        self.assertEqual(resp.status, 301)
        self.assertEqual(resp.header("location"), "/directory/")

    def test_t2_10_4_subpath_directory_html_not_stripped_to_root(self):
        resp = self.wsgi.get("/directory.html", script_name="/directory")
        # Must NOT strip /directory prefix off /directory.html into /.html (404)
        self.assertEqual(resp.status, 200)
        self.assertIn('id="listings-grid"', resp.text)

    def test_t2_10_5_unsupported_http_methods_return_405_json(self):
        for method in ("PUT", "DELETE", "PATCH"):
            resp = self.http.request(method, "/api/listings")
            self.assertEqual(resp.status, 405, f"Expected 405 for {method}, got {resp.status}")
            self.assertIsInstance(resp.data, dict)


class _StubFlutterwaveHandler(http.server.BaseHTTPRequestHandler):
    """Minimal local Flutterwave v3 stub returning an underpaid NGN 1 transaction."""

    def do_GET(self):  # noqa: N802
        body = json.dumps(
            {
                "status": "success",
                "data": {"status": "successful", "amount": 1, "currency": "NGN"},
            }
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):  # noqa: A002
        return


class TestTier2StandaloneEnvironments(unittest.TestCase):
    """Standalone-environment Tier 2 tests (no enclosing active LagosTestEnvironment)."""

    def test_t2_6_1_verify_rejects_tampered_expected_amount_and_underpayment(self):
        stub_server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _StubFlutterwaveHandler)
        stub_port = stub_server.server_address[1]
        stub_thread = threading.Thread(target=stub_server.serve_forever, daemon=True)
        stub_thread.start()
        try:
            with LagosTestEnvironment(test_mode="1", flw_base_url=f"http://127.0.0.1:{stub_port}/v3") as env:
                token, _, _ = env.register_vendor(email="tamper@lagos.ng", business_name="Tamper Biz")
                sub_id = (
                    env.http.post(
                        "/api/submissions",
                        json_body=env.create_submission_payload(
                            business_name="Tamper Biz",
                            plan_tier="featured",
                            contact_email="tamper@lagos.ng",
                        ),
                        headers=env.vendor_headers(token),
                    ).data
                    or {}
                ).get("submission_id", "")
                self.assertEqual(env.http.post(f"/api/admin/submissions/{sub_id}/accept", headers=env.admin_headers()).status, 200)

                intent_resp = env.http.post(
                    "/api/payments/intent",
                    json_body={"payment_type": "submission", "target_id": sub_id},
                    headers=env.vendor_headers(token),
                )
                self.assertIn(intent_resp.status, (200, 201))
                tx_ref = (intent_resp.data or {}).get("tx_ref", "")
                self.assertEqual((intent_resp.data or {}).get("amount"), 100000)

                # 1. Client-supplied expected_amount=1 must either be rejected (400)
                #    OR completely ignored in favor of authoritative 100000 payment_intents amount.
                tampered = env.http.post(
                    "/api/payments/verify",
                    json_body={
                        "transaction_id": "mock_tamper_1",
                        "tx_ref": tx_ref,
                        "payment_type": "submission",
                        "target_id": sub_id,
                        "expected_amount": 1,
                    },
                    headers=env.vendor_headers(token),
                )
                self.assertIn(tampered.status, (200, 400), f"Unexpected verify status: {tampered.status} {tampered.text}")
                if tampered.status == 200:
                    self.assertEqual((tampered.data or {}).get("amount"), 100000)
                    conn = sqlite3.connect(env.db_path)
                    try:
                        row = conn.execute("SELECT amount FROM payments WHERE tx_ref = ?", (tx_ref,)).fetchone()
                        self.assertIsNotNone(row)
                        self.assertEqual(row[0], 100000)
                    finally:
                        conn.close()

                # 2. Actual underpayment reported by Flutterwave (amount=1 vs intent 100000) MUST return 400
                tok2, _, _ = env.register_vendor(email="underpay@lagos.ng", business_name="Underpay Biz")
                sub2 = (
                    env.http.post(
                        "/api/submissions",
                        json_body=env.create_submission_payload(
                            business_name="Underpay Biz",
                            plan_tier="featured",
                            contact_email="underpay@lagos.ng",
                        ),
                        headers=env.vendor_headers(tok2),
                    ).data
                    or {}
                ).get("submission_id", "")
                self.assertEqual(env.http.post(f"/api/admin/submissions/{sub2}/accept", headers=env.admin_headers()).status, 200)
                int2 = env.http.post(
                    "/api/payments/intent",
                    json_body={"payment_type": "submission", "target_id": sub2},
                    headers=env.vendor_headers(tok2),
                )
                self.assertIn(int2.status, (200, 201))
                tx_ref2 = (int2.data or {}).get("tx_ref", "")
                underpaid = env.http.post(
                    "/api/payments/verify",
                    json_body={
                        "transaction_id": "777888",
                        "tx_ref": tx_ref2,
                        "payment_type": "submission",
                        "target_id": sub2,
                    },
                    headers=env.vendor_headers(tok2),
                )
                self.assertEqual(underpaid.status, 400, f"Underpaid Flutterwave tx was not rejected! {underpaid.status} {underpaid.text}")
                self.assertEqual((env.http.get("/api/listings?q=Underpay%20Biz").data or {}).get("listings"), [])

                # 3a. Unknown tx_ref with nonexistent target_id MUST return 400/404 under both strict-intent and fallback
                missing_ref_unknown_target = env.http.post(
                    "/api/payments/verify",
                    json_body={
                        "transaction_id": "mock_missing_ref_unknown",
                        "tx_ref": "nonexistent-tamper-ref",
                        "payment_type": "submission",
                        "target_id": "nonexistent-sub-999",
                        "expected_amount": 1,
                    },
                    headers=env.vendor_headers(tok2),
                )
                self.assertIn(missing_ref_unknown_target.status, (400, 404))

                # 3b. Unknown tx_ref with valid owned sub2: strict-intent rejects (400/404), OR PROJECT.md:129
                #     backward-compat fallback derives 100000 from DB sub2 (never trusting client expected_amount=1).
                missing_ref_owned = env.http.post(
                    "/api/payments/verify",
                    json_body={
                        "transaction_id": "mock_missing_ref",
                        "tx_ref": "nonexistent-tamper-ref",
                        "payment_type": "submission",
                        "target_id": sub2,
                        "expected_amount": 1,
                    },
                    headers=env.vendor_headers(tok2),
                )
                self.assertIn(
                    missing_ref_owned.status,
                    (200, 400, 404),
                    f"Unexpected missing_ref status: {missing_ref_owned.status} {missing_ref_owned.text}",
                )
                if missing_ref_owned.status == 200:
                    self.assertEqual((missing_ref_owned.data or {}).get("amount"), 100000)
                    conn = sqlite3.connect(env.db_path)
                    try:
                        row = conn.execute(
                            "SELECT amount FROM payments WHERE tx_ref = ?",
                            ("nonexistent-tamper-ref",),
                        ).fetchone()
                        self.assertIsNotNone(row)
                        self.assertEqual(float(row[0]), 100000.0)
                    finally:
                        conn.close()
        finally:
            stub_server.shutdown()
            stub_server.server_close()
            stub_thread.join(timeout=5.0)

    def test_t2_6_2_webhook_fails_closed_on_wrong_missing_or_empty_secret_hash(self):
        body = {"event": "charge.completed", "data": {"status": "successful", "tx_ref": "tx_bad_1", "amount": 30000}}
        with LagosTestEnvironment() as env:
            self.assertEqual(env.http.post("/api/payments/webhook", json_body=body).status, 401)
            self.assertEqual(
                env.http.post("/api/payments/webhook", json_body=body, headers={"verif-hash": "wrong-hash"}).status,
                401,
            )

        # Empty FLW_SECRET_HASH must also fail closed!
        with LagosTestEnvironment(flw_secret_hash="") as empty_env:
            r_empty = empty_env.http.post("/api/payments/webhook", json_body=body, headers={"verif-hash": ""})
            self.assertIn(r_empty.status, (401, 503), f"Empty FLW_SECRET_HASH failed open: {r_empty.status}")

    def test_t2_6_5_production_mode_rejects_mock_transactions(self):
        stdout_buf = io.StringIO()
        with contextlib.redirect_stdout(stdout_buf):
            with LagosTestEnvironment(
                test_mode=None,
                flw_secret_key="FLWSECK_TEST-mock",
                flw_base_url="http://127.0.0.1:1",
            ) as prod_env:
                self.assertEqual(os.environ.get("LAGOS_TEST_MODE"), "0")
                self.assertEqual(os.environ.get("RESEND_API_KEY"), "")

                tok, _, _ = prod_env.register_vendor(email="prod@lagos.ng", business_name="Prod Mode Biz")
                sub_id = (
                    prod_env.http.post(
                        "/api/submissions",
                        json_body=prod_env.create_submission_payload(business_name="Prod Mode Biz", contact_email="prod@lagos.ng"),
                        headers=prod_env.vendor_headers(tok),
                    ).data
                    or {}
                ).get("submission_id", "")
                prod_env.http.post(f"/api/admin/submissions/{sub_id}/accept", headers=prod_env.admin_headers())

                # Both mock_ prefix AND numeric transaction_id hitting URLError (despite FLWSECK_TEST) must fail closed (400)
                _, verify_mock = prod_env.create_payment_intent_and_verify(tok, "submission", sub_id, tx_id_prefix="mock_")
                self.assertEqual(verify_mock.status, 400, f"Production mode accepted mock_ transaction! {verify_mock.text}")

                intent_resp = prod_env.http.post(
                    "/api/payments/intent",
                    json_body={"payment_type": "submission", "target_id": sub_id},
                    headers=prod_env.vendor_headers(tok),
                )
                tx_ref = (intent_resp.data or {}).get("tx_ref", "")
                verify_num = prod_env.http.post(
                    "/api/payments/verify",
                    json_body={
                        "transaction_id": "999888",
                        "tx_ref": tx_ref,
                        "payment_type": "submission",
                        "target_id": sub_id,
                    },
                    headers=prod_env.vendor_headers(tok),
                )
                self.assertEqual(verify_num.status, 400, f"Production mode auto-verified URLError via FLWSECK_TEST! {verify_num.text}")

                email_log = _wait_for_email_log(prod_env, "prod@lagos.ng")
                self.assertIn("prod@lagos.ng", email_log)

        self.assertNotIn("[Email Service / Resend] Sent email", stdout_buf.getvalue())

    def test_t2_8_2_wrong_passkey_and_empty_passkey_fail_closed(self):
        with LagosTestEnvironment() as env:
            self.assertEqual(env.http.get("/api/admin/metrics", headers={"X-Admin-Key": "wrong-passkey"}).status, 401)
            self.assertEqual(env.http.get("/api/admin/metrics", headers={"X-Admin-Key": "lagosupdates2026"}).status, 401)

        with LagosTestEnvironment(admin_passkey="") as empty_admin_env:
            self.assertEqual(empty_admin_env.http.get("/api/admin/metrics", headers={"X-Admin-Key": ""}).status, 401)
            self.assertEqual(empty_admin_env.http.get("/api/admin/metrics", headers={"X-Admin-Key": "lagosupdates2026"}).status, 401)


if __name__ == "__main__":
    unittest.main(verbosity=2)
