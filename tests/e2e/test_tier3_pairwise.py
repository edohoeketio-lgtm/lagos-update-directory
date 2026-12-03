"""
Tier 3 Opaque-Box E2E Tests: Pairwise Cross-Feature Combinatorial Scenarios.

Covers >= 6 major pairwise cross-feature combinations:
1. T3.1 Webhook-before-verify race + auto-publish + idempotent verify
2. T3.2 Verify-before-webhook race + idempotency
3. T3.3 Register -> submit "other: Luxury Spa" -> plan-preserving accept -> pay -> filter public listings
4. T3.4 Edit request with XSS payload -> admin approve -> sanitized public listing & safe rendering
5. T3.5 Subpath /directory + image upload + /directory/uploads/<file> + clean URLs + /directory/api/listings
6. T3.6 Legacy vendor & OAuth user unified review moderation -> public rating + PII stripped
"""
from __future__ import annotations

import json
import sqlite3
import unittest

from tests.e2e.harness import LagosTestEnvironment


class TestTier3Pairwise(unittest.TestCase):
    def setUp(self) -> None:
        self.env = LagosTestEnvironment().start()
        self.http = self.env.http
        self.wsgi = self.env.wsgi

    def tearDown(self) -> None:
        self.env.stop()

    def test_t3_1_webhook_before_verify_race_auto_publishes_and_deduplicates(self):
        token, _, _ = self.env.register_vendor(email="race1@lagos.ng", business_name="Race One Suites")
        sub_resp = self.http.post(
            "/api/submissions",
            json_body=self.env.create_submission_payload(
                business_name="Race One Suites",
                plan_tier="featured_1w",
                contact_email="race1@lagos.ng",
            ),
            headers=self.env.vendor_headers(token),
        )
        self.assertEqual(sub_resp.status, 201)
        sub_id = (sub_resp.data or {}).get("submission_id", "")

        acc_resp = self.http.post(f"/api/admin/submissions/{sub_id}/accept", headers=self.env.admin_headers())
        self.assertEqual(acc_resp.status, 200)
        self.assertEqual((acc_resp.data or {}).get("amount"), 35000)

        intent_resp = self.http.post(
            "/api/payments/intent",
            json_body={"payment_type": "submission", "target_id": sub_id},
            headers=self.env.vendor_headers(token),
        )
        self.assertIn(intent_resp.status, (200, 201))
        tx_ref = (intent_resp.data or {}).get("tx_ref", "")

        # 1. Webhook arrives BEFORE /verify
        wh_resp = self.http.post(
            "/api/payments/webhook",
            json_body={
                "event": "charge.completed",
                "data": {
                    "id": 500101,
                    "tx_ref": tx_ref,
                    "flw_ref": "FLW_RACE1",
                    "amount": 35000,
                    "currency": "NGN",
                    "status": "successful",
                    "meta": {"payment_type": "submission", "target_id": sub_id},
                    "customer": {"email": "race1@lagos.ng", "name": "Race One"},
                },
            },
            headers=self.env.webhook_headers(),
        )
        self.assertEqual(wh_resp.status, 200)

        live_after_wh = (self.http.get("/api/listings?q=Race%20One%20Suites").data or {}).get("listings", [])
        self.assertEqual(len(live_after_wh), 1, "Webhook must auto-publish accepted submission")
        self.assertTrue(live_after_wh[0].get("promoted"))

        # 2. Client /verify arrives AFTER webhook -> idempotent, zero duplicate listings/payments
        ver_resp = self.http.post(
            "/api/payments/verify",
            json_body={
                "transaction_id": "500101",
                "tx_ref": tx_ref,
                "payment_type": "submission",
                "target_id": sub_id,
            },
            headers=self.env.vendor_headers(token),
        )
        self.assertEqual(ver_resp.status, 200)
        self.assertTrue((ver_resp.data or {}).get("already_processed"))

        live_after_ver = (self.http.get("/api/listings?q=Race%20One%20Suites").data or {}).get("listings", [])
        self.assertEqual(len(live_after_ver), 1, "Duplicate listing created on verify-after-webhook")

        conn = sqlite3.connect(self.env.db_path)
        try:
            pay_cnt = conn.execute("SELECT COUNT(*) FROM payments WHERE tx_ref = ?", (tx_ref,)).fetchone()[0]
            self.assertEqual(pay_cnt, 1)
        finally:
            conn.close()

    def test_t3_2_verify_before_webhook_race_idempotent_fulfillment(self):
        token, _, _ = self.env.register_vendor(email="race2@lagos.ng", business_name="Race Two Suites")
        sub_id = (
            self.http.post(
                "/api/submissions",
                json_body=self.env.create_submission_payload(
                    business_name="Race Two Suites",
                    plan_tier="featured_2w",
                    contact_email="race2@lagos.ng",
                ),
                headers=self.env.vendor_headers(token),
            ).data
            or {}
        ).get("submission_id", "")
        self.assertEqual(self.http.post(f"/api/admin/submissions/{sub_id}/accept", headers=self.env.admin_headers()).status, 200)

        intent_resp, ver_resp = self.env.create_payment_intent_and_verify(token, "submission", sub_id)
        self.assertIn(intent_resp.status, (200, 201))
        self.assertEqual(ver_resp.status, 200)
        tx_ref = (intent_resp.data or {}).get("tx_ref", "")
        feat_before = (
            (self.http.get("/api/listings?q=Race%20Two%20Suites").data or {}).get("listings", [{}])[0].get("id")
        )
        self.assertTrue(feat_before)
        detail_before = (self.http.get(f"/api/listings/{feat_before}").data or {}).get("listing", {}).get("featuredUntil")

        # Duplicate webhook arrives second
        wh_resp = self.http.post(
            "/api/payments/webhook",
            json_body={
                "event": "charge.completed",
                "data": {
                    "id": 500202,
                    "tx_ref": tx_ref,
                    "flw_ref": "FLW_RACE2",
                    "amount": 60000,
                    "currency": "NGN",
                    "status": "successful",
                    "meta": {"payment_type": "submission", "target_id": sub_id},
                    "customer": {"email": "race2@lagos.ng"},
                },
            },
            headers=self.env.webhook_headers(),
        )
        self.assertEqual(wh_resp.status, 200)
        detail_after = (self.http.get(f"/api/listings/{feat_before}").data or {}).get("listing", {}).get("featuredUntil")
        self.assertEqual(detail_before, detail_after)

        conn = sqlite3.connect(self.env.db_path)
        try:
            pay_cnt = conn.execute("SELECT COUNT(*) FROM payments WHERE tx_ref = ?", (tx_ref,)).fetchone()[0]
            self.assertEqual(pay_cnt, 1)
        finally:
            conn.close()

    def test_t3_3_register_submit_other_category_accept_pay_and_filter(self):
        token, _, reg = self.env.register_vendor(email="luxspa@lagos.ng", business_name="Aesthetic Luxury Spa")
        self.assertEqual(reg.status, 201)

        sub_resp = self.http.post(
            "/api/submissions",
            json_body=self.env.create_submission_payload(
                business_name="Aesthetic Luxury Spa",
                category="other: Luxury Spa",
                area="Ikoyi",
                plan_tier="featured_1w",
                contact_email="luxspa@lagos.ng",
            ),
            headers=self.env.vendor_headers(token),
        )
        self.assertEqual(sub_resp.status, 201)
        sub_id = (sub_resp.data or {}).get("submission_id", "")

        acc_resp = self.http.post(f"/api/admin/submissions/{sub_id}/accept", headers=self.env.admin_headers())
        self.assertEqual(acc_resp.status, 200)
        self.assertEqual((acc_resp.data or {}).get("amount"), 35000)

        intent_resp, ver_resp = self.env.create_payment_intent_and_verify(token, "submission", sub_id)
        self.assertIn(intent_resp.status, (200, 201))
        self.assertEqual(ver_resp.status, 200)

        filtered = (self.http.get("/api/listings?category=other:%20luxury%20spa").data or {}).get("listings", [])
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0].get("name"), "Aesthetic Luxury Spa")
        self.assertTrue(filtered[0].get("promoted"))

    def test_t3_4_edit_request_with_xss_approved_and_sanitized_in_public_listing(self):
        token, _, reg = self.env.register_vendor(email="xss_pair@lagos.ng", business_name="Safe Spot")
        self.assertEqual(reg.status, 201)
        sub_id = (
            self.http.post(
                "/api/submissions",
                json_body=self.env.create_submission_payload(business_name="Safe Spot", contact_email="xss_pair@lagos.ng"),
                headers=self.env.vendor_headers(token),
            ).data
            or {}
        ).get("submission_id", "")
        lid = (self.http.post(f"/api/admin/submissions/{sub_id}/approve", headers=self.env.admin_headers()).data or {}).get("listing_id", "")

        edit_resp = self.http.post(
            f"/api/vendor/listings/{lid}/request-edit",
            json_body={
                "name": '<img src=x onerror=alert(1)>Safe Spot Updated',
                "description": '<script>fetch("https://evil.test")</script>Premier hospitality.',
                "price_range": "₦50,000 - ₦90,000",
            },
            headers=self.env.vendor_headers(token),
        )
        self.assertEqual(edit_resp.status, 200)
        req_id = (edit_resp.data or {}).get("request_id", "")
        self.assertEqual(self.http.post(f"/api/admin/requests/{req_id}/approve", headers=self.env.admin_headers()).status, 200)

        pub = (self.http.get(f"/api/listings/{lid}").data or {}).get("listing", {})
        self.assertNotIn("<img", pub.get("name", ""))
        self.assertNotIn("<script", pub.get("description", ""))
        self.assertEqual(pub.get("priceRange"), "₦50,000 - ₦90,000")

        # Also verify frontend portals contain escapeHtml protections
        for page in ("/js/app.js", "/vendor.html", "/admin.html", "/listing.html"):
            self.assertIn("escapeHtml", self.http.get(page).text)

    def test_t3_5_subpath_directory_upload_clean_urls_and_api_rewriting(self):
        reg = self.wsgi.post(
            "/directory/api/vendor/register",
            script_name="/directory",
            json_body={
                "email": "subpath_up@lagos.ng",
                "password": "Password123!",
                "business_name": "Subpath Bistro",
                "whatsapp": "08031234567",
                "rc_number": "RC 7711223",
            },
        )
        self.assertEqual(reg.status, 201)
        token = (reg.data or {}).get("token", "")

        sub_resp = self.wsgi.post(
            "/directory/api/submissions",
            script_name="/directory",
            json_body=self.env.create_submission_payload(
                business_name="Subpath Bistro",
                contact_email="subpath_up@lagos.ng",
                photos=[self.env.create_valid_png_b64()],
            ),
            headers=self.env.vendor_headers(token),
        )
        self.assertEqual(sub_resp.status, 201)
        sub_id = (sub_resp.data or {}).get("submission_id", "")

        app_resp = self.wsgi.post(
            f"/directory/api/admin/submissions/{sub_id}/approve",
            script_name="/directory",
            headers=self.env.admin_headers(),
        )
        self.assertEqual(app_resp.status, 200)
        lid = (app_resp.data or {}).get("listing_id", "")

        list_resp = self.wsgi.get("/directory/api/listings", script_name="/directory")
        self.assertEqual(list_resp.status, 200)
        created = next((x for x in (list_resp.data or {}).get("listings", []) if x.get("id") == lid), None)
        self.assertIsNotNone(created)
        photo_url = created["photos"][0]
        self.assertTrue(photo_url.startswith("/directory/uploads/"), f"Expected /directory/uploads/..., got {photo_url}")

        img_resp = self.wsgi.get(photo_url, script_name="/directory")
        self.assertEqual(img_resp.status, 200)
        self.assertIn("image/png", img_resp.header("content-type").lower())
        self.assertEqual(img_resp.header("x-content-type-options").lower(), "nosniff")

        detail_page = self.wsgi.get(f"/directory/listing?id={lid}", script_name="/directory")
        self.assertEqual(detail_page.status, 200)
        compact = detail_page.text.replace(" ", "").replace("'", '"')
        self.assertTrue(
            'window.__APP_BASE__="/directory"' in compact
            or ('varB="/directory"' in compact and "window.__APP_BASE__=B" in compact),
            "Subpath listing page missing window.__APP_BASE__='/directory'",
        )

    def test_t3_6_legacy_vendor_and_oauth_user_unified_review_moderation(self):
        v_token, _, _ = self.env.register_vendor(email="leg_rev@lagos.ng", business_name="Vendor Reviewer")
        u_tok = (
            self.http.post(
                "/api/auth/verify",
                json_body={"id_token": self.env.mock_firebase_token("oauth_u1", "oauth_rev@lagos.ng", "OAuth Reviewer")},
            ).data
            or {}
        ).get("session_token", "")

        r1 = (
            self.http.post(
                "/api/reviews",
                json_body={"listing_id": "1", "star_rating": 5, "comment": "Vendor reviewer loved the atmosphere."},
                headers=self.env.vendor_headers(v_token),
            ).data
            or {}
        ).get("review", {}).get("id", "")
        r2 = (
            self.http.post(
                "/api/reviews",
                json_body={"listing_id": "1", "star_rating": 2, "comment": "OAuth reviewer had slow check-in."},
                headers=self.env.vendor_headers(u_tok),
            ).data
            or {}
        ).get("review", {}).get("id", "")

        pending_ids = [r.get("id") for r in (self.http.get("/api/admin/reviews", headers=self.env.admin_headers()).data or {}).get("reviews", [])]
        self.assertIn(r1, pending_ids)
        self.assertIn(r2, pending_ids)

        # Approve vendor review, reject OAuth review
        self.assertEqual(self.http.post(f"/api/admin/reviews/{r1}/approve", headers=self.env.admin_headers()).status, 200)
        self.assertEqual(self.http.post(f"/api/admin/reviews/{r2}/reject", headers=self.env.admin_headers()).status, 200)

        pub = self.http.get("/api/listings/1/reviews").data or {}
        self.assertEqual(pub.get("count"), 1)
        self.assertEqual(pub.get("average_rating"), 5.0)
        self.assertEqual(pub["reviews"][0]["id"], r1)
        self.assertNotIn("email", pub["reviews"][0])
        self.assertNotIn("leg_rev@lagos.ng", json.dumps(pub["reviews"][0]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
