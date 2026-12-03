"""
Tier 4 Opaque-Box E2E Tests: Full Real-World Application Workloads.

Covers >= 6 complete end-to-end user/vendor/admin/adversarial journeys:
- T4.1 Full onboarding -> photo upload -> plan-preserved accept (featured_2w ₦60k) -> intent + verify -> live featured discovery + view increment + photo fetch
- T4.2 Editorial rejection -> vendor sees reason -> immediate fix & re-submission -> accept -> pay -> live
- T4.3 Full post-launch management (edit -> pause -> resume -> boost -> 30d renewal -> delete)
- T4.4 Visitor OAuth -> review moderation -> public rating & PII check -> progressive vendor profile upgrade -> business submission
- T4.5 Adversarial security sweep against live server & WSGI subpath
- T4.6 Full cPanel /directory subpath deployment user/vendor/admin/upload journey
"""
from __future__ import annotations

import json
import unittest
from datetime import datetime

from tests.e2e.harness import LagosTestEnvironment


def _parse_iso_dt(value: str) -> datetime | None:
    if not value:
        return None
    raw = str(value).strip().rstrip("Z")
    for fmt in (None, "%Y-%m-%d", "%Y-%m-%d %H:%M:%S"):
        try:
            if fmt is None:
                return datetime.fromisoformat(raw)
            return datetime.strptime(raw, fmt)
        except Exception:
            continue
    return None


class TestTier4Workflows(unittest.TestCase):
    def setUp(self) -> None:
        self.env = LagosTestEnvironment().start()
        self.http = self.env.http
        self.wsgi = self.env.wsgi

    def tearDown(self) -> None:
        self.env.stop()

    def test_t4_1_full_onboarding_upload_plan_accept_pay_featured_discovery(self):
        # 1. Vendor registers & checks session
        token, _, reg = self.env.register_vendor(
            email="chef_t4@lagos.ng",
            business_name="Chef Adeola Kitchen",
            whatsapp="08035550101",
            rc_number="RC 4455667",
        )
        self.assertEqual(reg.status, 201)
        self.assertEqual(self.http.get("/api/vendor/me", headers=self.env.vendor_headers(token)).status, 200)

        # 2. Submits application with 2 photos + featured_2w (₦60k / 14d)
        sub_resp = self.http.post(
            "/api/submissions",
            json_body=self.env.create_submission_payload(
                business_name="Chef Adeola Kitchen",
                rc_number="RC 4455667",
                category="private-chef",
                area="Lekki Phase 1",
                plan_tier="featured_2w",
                contact_email="chef_t4@lagos.ng",
                photos=[self.env.create_valid_png_b64(), self.env.create_valid_jpeg_b64()],
            ),
            headers=self.env.vendor_headers(token),
        )
        self.assertEqual(sub_resp.status, 201)
        self.assertEqual((sub_resp.data or {}).get("photos_count"), 2)
        sub_id = (sub_resp.data or {}).get("submission_id", "")

        # 3. Admin views metrics & submissions, accepts preserving featured_2w (₦60,000)
        self.assertEqual(self.http.get("/api/admin/metrics", headers=self.env.admin_headers()).status, 200)
        subs_list = (self.http.get("/api/admin/submissions", headers=self.env.admin_headers()).data or {}).get("submissions", [])
        self.assertIn(sub_id, [s.get("id") for s in subs_list])

        acc_resp = self.http.post(f"/api/admin/submissions/{sub_id}/accept", headers=self.env.admin_headers())
        self.assertEqual(acc_resp.status, 200)
        self.assertEqual((acc_resp.data or {}).get("amount"), 60000)

        # 4. Vendor checks /public status (masked PII) & pays via /intent + /verify
        pub_sub = self.http.get(f"/api/submissions/{sub_id}/public")
        self.assertEqual(pub_sub.status, 200)
        pub_sub_obj = (pub_sub.data or {}).get("submission", {})
        self.assertEqual(pub_sub_obj.get("amount"), 60000)
        self.assertNotEqual(pub_sub_obj.get("contact_email"), "chef_t4@lagos.ng")

        intent_resp, verify_resp = self.env.create_payment_intent_and_verify(token, "submission", sub_id)
        self.assertIn(intent_resp.status, (200, 201))
        self.assertEqual((intent_resp.data or {}).get("amount"), 60000)
        self.assertEqual(verify_resp.status, 200)

        # 5. Public discovery, detail view, view increment, photo fetch
        feat_resp = self.http.get("/api/listings?featured=1&q=Adeola")
        self.assertEqual(feat_resp.status, 200)
        items = (feat_resp.data or {}).get("listings", [])
        self.assertEqual(len(items), 1)
        lid = items[0]["id"]
        self.assertTrue(items[0].get("promoted"))

        detail = (self.http.get(f"/api/listings/{lid}").data or {}).get("listing", {})
        feat_dt = _parse_iso_dt(detail.get("featuredUntil", ""))
        self.assertIsNotNone(feat_dt)
        self.assertGreaterEqual((feat_dt - datetime.now()).days, 13)

        v1 = (self.http.post(f"/api/listings/{lid}/view").data or {}).get("views_count")
        self.assertEqual(v1, detail.get("views_count", 0) + 1)

        photo_url = detail["photos"][0]
        img_resp = self.http.get(photo_url)
        self.assertEqual(img_resp.status, 200)
        self.assertEqual(img_resp.header("x-content-type-options").lower(), "nosniff")

    def test_t4_2_editorial_rejection_fix_and_immediate_resubmission_approval(self):
        token, _, _ = self.env.register_vendor(email="rej_t4@lagos.ng", business_name="Ikeja Rooftop Bar")

        sub1_resp = self.http.post(
            "/api/submissions",
            json_body=self.env.create_submission_payload(
                business_name="Ikeja Rooftop Bar",
                rc_number="RC 111222",
                contact_email="rej_t4@lagos.ng",
            ),
            headers=self.env.vendor_headers(token),
        )
        self.assertEqual(sub1_resp.status, 201)
        sub1_id = (sub1_resp.data or {}).get("submission_id", "")

        # Admin rejects with specific CAC mismatch note
        rej_resp = self.http.post(
            f"/api/admin/submissions/{sub1_id}/reject",
            json_body={"reason": "CAC RC 111222 does not match Ikeja Rooftop Bar Ltd"},
            headers=self.env.admin_headers(),
        )
        self.assertEqual(rej_resp.status, 200)

        # Vendor checks dashboard and sees rejection reason
        v_subs = (self.http.get("/api/vendor/submissions", headers=self.env.vendor_headers(token)).data or {}).get("submissions", [])
        self.assertEqual(v_subs[0].get("status"), "rejected")
        self.assertIn("CAC RC 111222", v_subs[0].get("notes", ""))

        # Vendor immediately re-submits corrected application with same business name
        sub2_resp = self.http.post(
            "/api/submissions",
            json_body=self.env.create_submission_payload(
                business_name="Ikeja Rooftop Bar",
                rc_number="RC 9911223",
                contact_email="rej_t4@lagos.ng",
            ),
            headers=self.env.vendor_headers(token),
        )
        self.assertEqual(sub2_resp.status, 201, f"Immediate re-submission after rejection failed: {sub2_resp.text}")
        sub2_id = (sub2_resp.data or {}).get("submission_id", "")
        self.assertNotEqual(sub2_id, sub1_id)

        # Admin accepts -> vendor pays -> listing goes live
        self.assertEqual(self.http.post(f"/api/admin/submissions/{sub2_id}/accept", headers=self.env.admin_headers()).status, 200)
        _, ver_resp = self.env.create_payment_intent_and_verify(token, "submission", sub2_id)
        self.assertEqual(ver_resp.status, 200)

        live = (self.http.get("/api/listings?q=Ikeja%20Rooftop%20Bar").data or {}).get("listings", [])
        self.assertEqual(len(live), 1)

    def test_t4_3_post_launch_lifecycle_edit_pause_resume_boost_renew_delete(self):
        # Launch listing
        token, _, _ = self.env.register_vendor(email="life_t4@lagos.ng", business_name="Victoria Bay Hotel")
        sub_id = (
            self.http.post(
                "/api/submissions",
                json_body=self.env.create_submission_payload(
                    business_name="Victoria Bay Hotel",
                    category="hotel",
                    contact_email="life_t4@lagos.ng",
                ),
                headers=self.env.vendor_headers(token),
            ).data
            or {}
        ).get("submission_id", "")
        lid = (self.http.post(f"/api/admin/submissions/{sub_id}/approve", headers=self.env.admin_headers()).data or {}).get("listing_id", "")

        # 1. Edit -> Admin approve
        edit_req_id = (
            self.http.post(
                f"/api/vendor/listings/{lid}/request-edit",
                json_body={"name": "Victoria Bay Suites", "price_range": "₦180,000 / night"},
                headers=self.env.vendor_headers(token),
            ).data
            or {}
        ).get("request_id", "")
        self.assertEqual(self.http.post(f"/api/admin/requests/{edit_req_id}/approve", headers=self.env.admin_headers()).status, 200)
        self.assertEqual((self.http.get(f"/api/listings/{lid}").data or {}).get("listing", {}).get("name"), "Victoria Bay Suites")

        # 2. Pause -> hidden publicly
        self.assertEqual(self.http.post(f"/api/admin/listings/{lid}/toggle-active", headers=self.env.admin_headers()).status, 200)
        self.assertEqual(self.http.get(f"/api/listings/{lid}").status, 404)

        # 3. Resume -> visible again
        self.assertEqual(self.http.post(f"/api/admin/listings/{lid}/toggle-active", headers=self.env.admin_headers()).status, 200)
        self.assertEqual(self.http.get(f"/api/listings/{lid}").status, 200)

        # 4. Boost 1_week (₦35k) via intent + verify
        b_int, b_ver = self.env.create_payment_intent_and_verify(token, "boost", lid, duration="1_week")
        self.assertIn(b_int.status, (200, 201))
        self.assertEqual(b_ver.status, 200)
        boosted = (self.http.get(f"/api/listings/{lid}").data or {}).get("listing", {})
        self.assertTrue(boosted.get("promoted"))
        self.assertGreaterEqual((_parse_iso_dt(boosted.get("featuredUntil", "")) - datetime.now()).days, 6)

        # 5. Renew 1_month (₦30k, +30d) via intent + verify
        r_int, r_ver = self.env.create_payment_intent_and_verify(token, "renewal", lid, duration="1_month")
        self.assertIn(r_int.status, (200, 201))
        self.assertEqual(r_ver.status, 200)
        v_list = (self.http.get("/api/vendor/listings", headers=self.env.vendor_headers(token)).data or {}).get("listings", [])
        exp_days = (_parse_iso_dt(v_list[0].get("expires_at", "")).date() - datetime.now().date()).days
        self.assertGreaterEqual(exp_days, 29)
        self.assertLess(exp_days, 90)

        # 6. Delete request -> Admin approve -> removed everywhere
        del_req_id = (
            self.http.post(
                f"/api/vendor/listings/{lid}/request-delete",
                json_body={"reason": "Closed for renovation"},
                headers=self.env.vendor_headers(token),
            ).data
            or {}
        ).get("request_id", "")
        self.assertEqual(self.http.post(f"/api/admin/requests/{del_req_id}/approve", headers=self.env.admin_headers()).status, 200)
        self.assertEqual(self.http.get(f"/api/listings/{lid}").status, 404)
        admin_ids = [x.get("id") for x in (self.http.get("/api/admin/listings", headers=self.env.admin_headers()).data or {}).get("listings", [])]
        self.assertNotIn(lid, admin_ids)

    def test_t4_4_visitor_oauth_review_moderation_and_progressive_vendor_upgrade(self):
        # 1. Visitor signs in via mock Firebase token
        id_tok = self.env.mock_firebase_token(uid="t4_visitor_1", email="amaka@lagos.ng", name="Amaka Nwosu")
        auth_resp = self.http.post("/api/auth/verify", json_body={"id_token": id_tok})
        self.assertEqual(auth_resp.status, 200)
        sess = (auth_resp.data or {}).get("session_token", "")
        self.assertFalse((auth_resp.data or {}).get("user", {}).get("has_vendor_profile"))

        # 2. Submits review -> hidden until admin approves
        rev_resp = self.http.post(
            "/api/reviews",
            json_body={"listing_id": "1", "star_rating": 5, "comment": "Unmatched hospitality and clean poolside suites."},
            headers=self.env.vendor_headers(sess),
        )
        self.assertEqual(rev_resp.status, 201)
        rev_id = (rev_resp.data or {}).get("review", {}).get("id", "")
        self.assertEqual((self.http.get("/api/listings/1/reviews").data or {}).get("count"), 0)

        # 3. Admin approves -> public rating updates & email PII stripped
        self.assertEqual(self.http.post(f"/api/admin/reviews/{rev_id}/approve", headers=self.env.admin_headers()).status, 200)
        pub_revs = self.http.get("/api/listings/1/reviews").data or {}
        self.assertEqual(pub_revs.get("count"), 1)
        self.assertEqual(pub_revs.get("average_rating"), 5.0)
        self.assertNotIn("amaka@lagos.ng", json.dumps(pub_revs["reviews"][0]))
        self.assertNotIn("email", pub_revs["reviews"][0])

        # 4. Same visitor upgrades to vendor profile with valid CAC and submits business
        prof_resp = self.http.post(
            "/api/vendor/profile",
            json_body={"business_name": "Amaka Events Ltd", "cac_number": "RC 5544332", "whatsapp": "08021112233"},
            headers=self.env.vendor_headers(sess),
        )
        self.assertEqual(prof_resp.status, 200)
        self.assertTrue((self.http.get("/api/auth/me", headers=self.env.vendor_headers(sess)).data or {}).get("user", {}).get("has_vendor_profile"))

        sub_resp = self.http.post(
            "/api/submissions",
            json_body=self.env.create_submission_payload(
                business_name="Amaka Events Ltd",
                rc_number="RC 5544332",
                contact_name="Amaka Nwosu",
                contact_email="amaka@lagos.ng",
            ),
            headers=self.env.vendor_headers(sess),
        )
        self.assertEqual(sub_resp.status, 201)

    def test_t4_5_adversarial_security_sweep_live_http_and_wsgi(self):
        # Create victim vendor + listing
        tok_victim, _, _ = self.env.register_vendor(email="victim_t4@lagos.ng", business_name="Victim Luxury Villa")
        sub_id = (
            self.http.post(
                "/api/submissions",
                json_body=self.env.create_submission_payload(business_name="Victim Luxury Villa", contact_email="victim_t4@lagos.ng"),
                headers=self.env.vendor_headers(tok_victim),
            ).data
            or {}
        ).get("submission_id", "")
        lid_victim = (self.http.post(f"/api/admin/submissions/{sub_id}/approve", headers=self.env.admin_headers()).data or {}).get("listing_id", "")

        tok_attacker, _, _ = self.env.register_vendor(email="attacker_t4@lagos.ng", business_name="Victim Luxury Villa")

        # 1. LFI & directory listing & header spoof
        for bad_path in ("/.env", "/%2eenv", "/img/../.env", "/scripts/", "/data/directory.db"):
            self.assertEqual(self.http.get(bad_path).status, 403, f"Expected 403 on {bad_path}")
        self.assertEqual(self.http.get("/.env", headers={"X-Forwarded-Uri": "/index.html"}).status, 403)

        # 2. Admin ?admin_key= & query-string ?token= banned
        self.assertEqual(self.http.get(f"/api/admin/metrics?admin_key={self.env.admin_passkey}").status, 401)
        self.assertEqual(self.http.get(f"/api/vendor/me?token={tok_victim}").status, 401)

        # 3. Unauthenticated /intent, tampered amount, bad webhook signature, null webhook meta
        self.assertEqual(self.http.post("/api/payments/intent", json_body={"payment_type": "boost", "target_id": lid_victim}).status, 401)
        r_ver = self.http.post(
            "/api/payments/verify",
            json_body={"transaction_id": "mock_evil_1", "tx_ref": "nonexistent_ref", "expected_amount": 1, "payment_type": "submission", "target_id": sub_id},
        )
        self.assertIn(r_ver.status, (400, 401, 403, 404))
        self.assertEqual(self.http.post("/api/payments/webhook", json_body={"event": "charge.completed", "data": {"status": "successful"}}).status, 401)
        self.assertEqual(
            self.http.post(
                "/api/payments/webhook",
                json_body={"event": "charge.completed", "data": {"id": 1, "tx_ref": "null_meta_sweep", "amount": 100, "status": "successful", "meta": None, "customer": None}},
                headers=self.env.webhook_headers(),
            ).status,
            200,
        )

        # 4. Cross-vendor IDOR + name-collision spy
        self.assertEqual(self.http.get("/api/vendor/listings", headers=self.env.vendor_headers(tok_attacker)).data.get("listings"), [])
        for route in (f"/api/vendor/listings/{lid_victim}/request-edit", f"/api/vendor/listings/{lid_victim}/renew", f"/api/vendor/listings/{lid_victim}/boost"):
            self.assertEqual(self.http.post(route, json_body={}, headers=self.env.vendor_headers(tok_attacker)).status, 403)

        # 5. Subpath SCRIPT_NAME reflected XSS blocked
        evil_wsgi = self.wsgi.get("/", script_name='/directory"><script>alert(1)</script>')
        self.assertNotIn("<script>alert(1)</script>", evil_wsgi.text)

    def test_t4_6_full_cpanel_directory_subpath_deployment_journey(self):
        # 1. Public pages & static assets under /directory
        self.assertEqual(self.wsgi.get("/directory/", script_name="/directory").status, 200)
        self.assertEqual(self.wsgi.get("/directory/directory", script_name="/directory").status, 200)
        self.assertEqual(self.wsgi.get("/directory/vendor.html", script_name="/directory").status, 200)
        self.assertEqual(self.wsgi.get("/directory/admin.html", script_name="/directory").status, 200)
        self.assertEqual(self.wsgi.get("/directory/css/styles.css", script_name="/directory").status, 200)
        self.assertIn("appUrl", self.wsgi.get("/directory/js/auth.js", script_name="/directory").text)
        self.assertIn("ensurePaymentConfig", self.wsgi.get("/directory/js/payments.js", script_name="/directory").text)
        self.assertIn("appUrl", self.wsgi.get("/directory/js/app.js", script_name="/directory").text)

        # 2. Payment config + vendor register + submission with photo under /directory
        cfg_resp = self.wsgi.get("/directory/api/payments/config", script_name="/directory")
        self.assertEqual(cfg_resp.status, 200)
        self.assertEqual((cfg_resp.data or {}).get("plans", {}).get("featured_2w", {}).get("amount"), 60000)

        reg = self.wsgi.post(
            "/directory/api/vendor/register",
            script_name="/directory",
            json_body={
                "email": "cpanel_vendor@lagos.ng",
                "password": "Password123!",
                "business_name": "Ikoyi Subpath Grill",
                "whatsapp": "08034445566",
                "rc_number": "RC 8877665",
            },
        )
        self.assertEqual(reg.status, 201)
        token = (reg.data or {}).get("token", "")

        sub_resp = self.wsgi.post(
            "/directory/api/submissions",
            script_name="/directory",
            json_body=self.env.create_submission_payload(
                business_name="Ikoyi Subpath Grill",
                rc_number="RC 8877665",
                plan_tier="featured_2w",
                contact_email="cpanel_vendor@lagos.ng",
                photos=[self.env.create_valid_png_b64()],
            ),
            headers=self.env.vendor_headers(token),
        )
        self.assertEqual(sub_resp.status, 201)
        sub_id = (sub_resp.data or {}).get("submission_id", "")

        # 3. Admin accepts via /directory -> Vendor creates intent & verifies -> Listing & photo live under /directory
        acc = self.wsgi.post(
            f"/directory/api/admin/submissions/{sub_id}/accept",
            script_name="/directory",
            headers=self.env.admin_headers(),
        )
        self.assertEqual(acc.status, 200)
        self.assertEqual((acc.data or {}).get("amount"), 60000)

        intent = self.wsgi.post(
            "/directory/api/payments/intent",
            script_name="/directory",
            json_body={"payment_type": "submission", "target_id": sub_id},
            headers=self.env.vendor_headers(token),
        )
        self.assertIn(intent.status, (200, 201))
        tx_ref = (intent.data or {}).get("tx_ref", "")

        verify = self.wsgi.post(
            "/directory/api/payments/verify",
            script_name="/directory",
            json_body={
                "transaction_id": "mock_cpanel_1",
                "tx_ref": tx_ref,
                "payment_type": "submission",
                "target_id": sub_id,
            },
            headers=self.env.vendor_headers(token),
        )
        self.assertEqual(verify.status, 200)

        listings_resp = self.wsgi.get("/directory/api/listings?q=Ikoyi%20Subpath%20Grill", script_name="/directory")
        self.assertEqual(listings_resp.status, 200)
        items = (listings_resp.data or {}).get("listings", [])
        self.assertEqual(len(items), 1)
        photo_url = items[0]["photos"][0]
        self.assertTrue(photo_url.startswith("/directory/uploads/"))
        self.assertEqual(self.wsgi.get(photo_url, script_name="/directory").status, 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
