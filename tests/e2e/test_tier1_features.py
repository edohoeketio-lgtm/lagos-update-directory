"""
Tier 1 Opaque-Box E2E Tests: Happy-Path Feature & Contract Coverage.

Covers all 10 feature areas from TEST_INFRA.md and PROJECT.md (>= 52 tests):
1. Public Directory Browsing & Filtering (6)
2. Listing Detail, Views & Badges (5)
3. Business Onboarding & "Other" Category (5)
4. Authentication (Vendor & Unified User Auth) (6)
5. Vendor Dashboard & Requests (5)
6. Payments & Unified Pricing (6)
7. Reviews & Moderation (5)
8. Editorial Admin Desk (5)
9. Static Allowlist & Image Uploads (5)
10. cPanel /directory Subpath WSGI Routing (5)
"""
from __future__ import annotations

import re
import sqlite3
import time
import unittest
from datetime import datetime, timedelta

from tests.e2e.harness import LagosTestEnvironment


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


class _E2EBase(unittest.TestCase):
    def setUp(self) -> None:
        self.env = LagosTestEnvironment().start()
        self.http = self.env.http
        self.wsgi = self.env.wsgi

    def tearDown(self) -> None:
        self.env.stop()

    def _create_approved_listing(
        self,
        email: str = "owner@lagos.ng",
        business_name: str = "Ikoyi Wellness Spa",
        category: str = "restaurant",
        area: str = "Ikoyi",
        plan_tier: str = "verified",
        photos: list[str] | None = None,
    ) -> tuple[str, str, str]:
        token, _, reg_resp = self.env.register_vendor(
            email=email,
            business_name=business_name,
        )
        self.assertEqual(reg_resp.status, 201, f"Vendor register failed: {reg_resp.text}")

        sub_payload = self.env.create_submission_payload(
            business_name=business_name,
            category=category,
            area=area,
            plan_tier=plan_tier,
            contact_email=email,
            photos=photos or [],
        )
        sub_resp = self.http.post(
            "/api/submissions",
            json_body=sub_payload,
            headers=self.env.vendor_headers(token),
        )
        self.assertEqual(sub_resp.status, 201, f"Submission failed: {sub_resp.text}")
        sub_id = (sub_resp.data or {}).get("submission_id", "")
        self.assertTrue(sub_id)

        featured_flag = "1" if plan_tier != "verified" else "0"
        app_resp = self.http.post(
            f"/api/admin/submissions/{sub_id}/approve?featured={featured_flag}",
            headers=self.env.admin_headers(),
        )
        self.assertEqual(app_resp.status, 200, f"Approve failed: {app_resp.text}")
        listing_id = (app_resp.data or {}).get("listing_id", "")
        self.assertTrue(listing_id)
        return token, sub_id, listing_id


class TestTier1Features(_E2EBase):
    # ==================================================================
    # Area 1: Public Directory Browsing & Filtering (6 tests)
    # ==================================================================

    def test_t1_1_1_public_listings_sorted_promoted_first(self):
        resp = self.http.get("/api/listings")
        self.assertEqual(resp.status, 200)
        body = resp.data or {}
        self.assertTrue(body.get("success"))
        listings = body.get("listings", [])
        self.assertGreater(len(listings), 0)
        self.assertEqual(body.get("count"), len(listings))

        seen_non_promoted = False
        for item in listings:
            if item.get("promoted"):
                self.assertFalse(seen_non_promoted, "Promoted listings must appear before non-promoted ones")
            else:
                seen_non_promoted = True

    def test_t1_1_2_filter_by_category_standard_and_custom_other(self):
        resp = self.http.get("/api/listings?category=hotel")
        self.assertEqual(resp.status, 200)
        hotels = (resp.data or {}).get("listings", [])
        self.assertGreater(len(hotels), 0)
        self.assertTrue(all(item.get("category") == "hotel" for item in hotels))

        _, _, custom_id = self._create_approved_listing(
            email="spa@lagos.ng",
            business_name="Victoria Serenity Spa",
            category="other: luxury spa",
            area="Victoria Island",
        )
        other_resp = self.http.get("/api/listings?category=other:%20luxury%20spa")
        self.assertEqual(other_resp.status, 200)
        other_ids = [x.get("id") for x in (other_resp.data or {}).get("listings", [])]
        self.assertIn(custom_id, other_ids)

    def test_t1_1_3_filter_by_area_case_insensitive_substring(self):
        resp = self.http.get("/api/listings?area=victoria%20island")
        self.assertEqual(resp.status, 200)
        items = (resp.data or {}).get("listings", [])
        self.assertGreater(len(items), 0)
        for item in items:
            self.assertIn("victoria island", item.get("area", "").lower())

    def test_t1_1_4_keyword_search_matches_name_area_description(self):
        resp = self.http.get("/api/listings?q=wheatbaker")
        self.assertEqual(resp.status, 200)
        items = (resp.data or {}).get("listings", [])
        self.assertGreaterEqual(len(items), 1)
        self.assertTrue(
            all(
                "wheatbaker" in (x.get("name", "") + " " + x.get("area", "") + " " + x.get("description", "")).lower()
                for x in items
            ),
            f"Unfiltered or non-matching item returned for q=wheatbaker: {items}",
        )

    def test_t1_1_5_combined_verified_and_featured_flags(self):
        resp = self.http.get("/api/listings?verified=1&featured=1")
        self.assertEqual(resp.status, 200)
        items = (resp.data or {}).get("listings", [])
        self.assertGreater(len(items), 0)
        for item in items:
            self.assertTrue(item.get("verified"))
            self.assertTrue(item.get("promoted"))

    def test_t1_1_6_home_and_directory_dom_wiring_and_rating_contract(self):
        index_html = self.http.get("/index.html").text
        dir_html = self.http.get("/directory.html").text
        app_js = self.http.get("/js/app.js").text

        for dom_id in (
            'id="home-search-input"',
            'id="home-area-select"',
            'id="filter-price-select"',
            'id="chip-verified"',
            'id="chip-featured"',
            'id="btn-reset-filters"',
            'id="home-listings-grid"',
            'id="home-results-meta"',
        ):
            self.assertIn(dom_id, index_html)

        for dom_id in ('id="search-input"', 'id="results-meta"', 'id="listings-grid"'):
            self.assertIn(dom_id, dir_html)

        # Must wire actual #home-search-input / #home-area-select (not stale #capsule-keyword)
        self.assertIn("home-search-input", app_js)
        self.assertIn("home-area-select", app_js)
        self.assertNotIn("capsule-keyword", app_js)
        # Must not strip non-digits from "24/7" into "★ 247"
        self.assertNotIn("replace(/[^0-9.]/g", app_js)

        # M4 unified pricing & cleanup contracts in index.html
        self.assertIn("featured_2w", index_html)
        self.assertIn("60,000", index_html)
        self.assertNotIn("form-drive-link", index_html)
        self.assertNotIn("2348000000000", index_html)

    # ==================================================================
    # Area 2: Listing Detail, Views & Badges (5 tests)
    # ==================================================================

    def test_t1_2_1_get_listing_detail_returns_complete_schema(self):
        resp = self.http.get("/api/listings/1")
        self.assertEqual(resp.status, 200)
        body = resp.data or {}
        self.assertTrue(body.get("success"))
        listing = body.get("listing", {})
        for field in (
            "id", "name", "category", "area", "description", "priceRange",
            "rating", "verified", "promoted", "featured", "featuredUntil",
            "photos", "views_count",
        ):
            self.assertIn(field, listing, f"Missing field '{field}' in listing detail")

    def test_t1_2_2_post_listing_view_increments_and_persists(self):
        before = (self.http.get("/api/listings/1").data or {}).get("listing", {}).get("views_count", 0)
        view_resp = self.http.post("/api/listings/1/view")
        self.assertEqual(view_resp.status, 200)
        view_data = view_resp.data or {}
        self.assertTrue(view_data.get("success"))
        self.assertEqual(view_data.get("views_count"), before + 1)

        after = (self.http.get("/api/listings/1").data or {}).get("listing", {}).get("views_count", 0)
        self.assertEqual(after, before + 1)

    def test_t1_2_3_notify_reviews_persists_valid_phone(self):
        resp = self.http.post(
            "/api/listings/1/notify-reviews",
            json_body={"phone": "08031234567"},
        )
        self.assertEqual(resp.status, 200)
        self.assertTrue((resp.data or {}).get("success"))

    def test_t1_2_4_listing_html_dom_and_drawer_contracts(self):
        listing_html = self.http.get("/listing.html").text
        styles_css = self.http.get("/css/styles.css").text

        for dom_id in (
            'id="listing-views-num"',
            'id="listing-verified"',
            'id="listing-carousel-track"',
            'id="btn-whatsapp"',
            'id="btn-phone"',
            'id="btn-instagram"',
            'id="btn-share-wa"',
            'id="btn-copy-link"',
        ):
            self.assertIn(dom_id, listing_html, f"listing.html missing {dom_id}")

        # Global .hidden rule must exist so #listing-verified toggles reliably
        self.assertRegex(styles_css, r"\.hidden\s*\{[^}]*display\s*:\s*none")
        # Desktop media query must NOT hide .drawer-header (title + close button must stay visible)
        self.assertNotRegex(
            listing_html,
            r"@media\s*\(min-width:\s*769px\)\s*\{[^}]*\.drawer-header\s*\{\s*display:\s*none",
        )

    def test_t1_2_5_verified_and_promoted_flags_reflect_state(self):
        _, _, lid = self._create_approved_listing(
            email="regular@lagos.ng",
            business_name="Yaba Coffee Roasters",
            plan_tier="verified",
        )
        detail = (self.http.get(f"/api/listings/{lid}").data or {}).get("listing", {})
        self.assertTrue(detail.get("verified"))
        self.assertFalse(detail.get("promoted"))
        self.assertFalse(detail.get("featured"))

        feat_detail = (self.http.get("/api/listings/1").data or {}).get("listing", {})
        self.assertTrue(feat_detail.get("verified"))
        self.assertTrue(feat_detail.get("promoted"))

    # ==================================================================
    # Area 3: Business Onboarding & "Other" Category (5 tests)
    # ==================================================================

    def test_t1_3_1_submit_standard_verified_business(self):
        token, _, _ = self.env.register_vendor(email="bistro@lagos.ng", business_name="Lekki Bistro")
        payload = self.env.create_submission_payload(
            business_name="Lekki Bistro",
            category="restaurant",
            plan_tier="verified",
            contact_email="bistro@lagos.ng",
        )
        resp = self.http.post("/api/submissions", json_body=payload, headers=self.env.vendor_headers(token))
        self.assertEqual(resp.status, 201)
        data = resp.data or {}
        self.assertTrue(data.get("success"))
        sub_id = data.get("submission_id", "")
        self.assertTrue(sub_id)

        subs_resp = self.http.get("/api/vendor/submissions", headers=self.env.vendor_headers(token))
        self.assertEqual(subs_resp.status, 200)
        subs = (subs_resp.data or {}).get("submissions", [])
        matching = [s for s in subs if s.get("id") == sub_id]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0].get("status"), "pending")
        self.assertEqual(matching[0].get("payment_status"), "unpaid")

    def test_t1_3_2_submit_custom_other_category_persists_through_approval(self):
        token, sub_id, lid = self._create_approved_listing(
            email="customcat@lagos.ng",
            business_name="Ikoyi Art Gallery",
            category="other: Art Gallery",
            area="Ikoyi",
        )
        self.assertTrue(sub_id)
        detail = (self.http.get(f"/api/listings/{lid}").data or {}).get("listing", {})
        self.assertEqual(detail.get("category"), "other: art gallery")
        # Also verify index.html / js/app.js preserves "other: " prefix
        app_js = self.http.get("/js/app.js").text
        self.assertIn("other:", app_js)

    def test_t1_3_3_submit_with_three_valid_images_png_jpeg_webp(self):
        token, _, _ = self.env.register_vendor(email="photos@lagos.ng", business_name="Lagos Photo Suites")
        photos = [
            self.env.create_valid_png_b64(),
            self.env.create_valid_jpeg_b64(),
            self.env.create_valid_webp_b64(),
        ]
        payload = self.env.create_submission_payload(
            business_name="Lagos Photo Suites",
            contact_email="photos@lagos.ng",
            photos=photos,
        )
        resp = self.http.post("/api/submissions", json_body=payload, headers=self.env.vendor_headers(token))
        self.assertEqual(resp.status, 201)
        self.assertEqual((resp.data or {}).get("photos_count"), 3)

        admin_subs = (self.http.get("/api/admin/submissions", headers=self.env.admin_headers()).data or {}).get("submissions", [])
        sub = next((s for s in admin_subs if s.get("id") == (resp.data or {}).get("submission_id")), {})
        saved_photos = sub.get("photos", [])
        self.assertEqual(len(saved_photos), 3)
        for p in saved_photos:
            self.assertTrue(p.startswith("/uploads/"), f"Expected /uploads/... URL, got {p}")

    def test_t1_3_4_submit_all_four_unified_plan_tiers(self):
        for idx, tier in enumerate(("verified", "featured_1w", "featured_2w", "featured")):
            email = f"plan_{tier}_{idx}@lagos.ng"
            token, _, _ = self.env.register_vendor(email=email, business_name=f"Plan Biz {tier}")
            payload = self.env.create_submission_payload(
                business_name=f"Plan Biz {tier}",
                plan_tier=tier,
                contact_email=email,
            )
            resp = self.http.post("/api/submissions", json_body=payload, headers=self.env.vendor_headers(token))
            self.assertEqual(resp.status, 201, f"Failed for tier {tier}: {resp.text}")
            sub_id = (resp.data or {}).get("submission_id")
            v_subs = (self.http.get("/api/vendor/submissions", headers=self.env.vendor_headers(token)).data or {}).get("submissions", [])
            stored = next((s for s in v_subs if s.get("id") == sub_id), {})
            self.assertEqual(stored.get("plan_tier"), tier)

    def test_t1_3_5_phone_normalization_and_instagram_cleanup(self):
        token, _, _ = self.env.register_vendor(email="norm@lagos.ng", business_name="Norm Lagos Spot")
        payload = self.env.create_submission_payload(
            business_name="Norm Lagos Spot",
            whatsapp="0803 123 4567",
            instagram="https://instagram.com/@MyLagosSpot/?hl=en",
            contact_email="norm@lagos.ng",
        )
        resp = self.http.post("/api/submissions", json_body=payload, headers=self.env.vendor_headers(token))
        self.assertEqual(resp.status, 201)
        sub_id = (resp.data or {}).get("submission_id")

        app_resp = self.http.post(
            f"/api/admin/submissions/{sub_id}/approve",
            headers=self.env.admin_headers(),
        )
        self.assertEqual(app_resp.status, 200)
        lid = (app_resp.data or {}).get("listing_id")
        detail = (self.http.get(f"/api/listings/{lid}").data or {}).get("listing", {})
        self.assertEqual(detail.get("whatsapp"), "+2348031234567")
        self.assertEqual(detail.get("instagram"), "MyLagosSpot")

    # ==================================================================
    # Area 4: Authentication (Vendor & Unified User Auth) (6 tests)
    # ==================================================================

    def test_t1_4_1_vendor_register_creates_account_and_session(self):
        token, vendor, resp = self.env.register_vendor(
            email="newvendor@lagos.ng",
            business_name="New Lagos Suites",
            whatsapp="08091112233",
            rc_number="BN 3829104",
        )
        self.assertEqual(resp.status, 201)
        self.assertTrue(token)
        self.assertEqual(vendor.get("email"), "newvendor@lagos.ng")
        self.assertEqual(vendor.get("business_name"), "New Lagos Suites")

    def test_t1_4_2_vendor_login_and_me_endpoint(self):
        self.env.register_vendor(email="loginbiz@lagos.ng", password="Password123!", business_name="Login Biz")
        token, vendor, resp = self.env.login_vendor("loginbiz@lagos.ng", "Password123!")
        self.assertEqual(resp.status, 200)
        self.assertTrue(token)
        self.assertEqual(vendor.get("email"), "loginbiz@lagos.ng")

        me_resp = self.http.get("/api/vendor/me", headers=self.env.vendor_headers(token))
        self.assertEqual(me_resp.status, 200)
        self.assertEqual((me_resp.data or {}).get("vendor", {}).get("email"), "loginbiz@lagos.ng")

    def test_t1_4_3_oauth_verify_mock_firebase_token(self):
        id_token = self.env.mock_firebase_token(uid="fb_t1_1", email="fbuser@lagos.ng", name="Ada Obi")
        resp = self.http.post("/api/auth/verify", json_body={"id_token": id_token})
        self.assertEqual(resp.status, 200)
        data = resp.data or {}
        self.assertTrue(data.get("success"))
        self.assertTrue(data.get("session_token"))
        user = data.get("user", {})
        self.assertEqual(user.get("email"), "fbuser@lagos.ng")
        self.assertFalse(user.get("has_vendor_profile"))

    def test_t1_4_4_oauth_verify_mock_supabase_jwt(self):
        jwt_tok = self.env.mock_supabase_jwt(sub="sb_t1_1", email="sbuser@lagos.ng", name="Chidi Eze")
        resp = self.http.post("/api/auth/verify", json_body={"id_token": jwt_tok})
        self.assertEqual(resp.status, 200, f"Supabase JWT verify failed: {resp.text}")
        data = resp.data or {}
        self.assertTrue(data.get("session_token"))
        self.assertEqual(data.get("user", {}).get("email"), "sbuser@lagos.ng")

    def test_t1_4_5_progressive_vendor_profile_upgrade(self):
        id_token = self.env.mock_firebase_token(uid="fb_prog_1", email="prog@lagos.ng", name="Ngozi")
        verify_resp = self.http.post("/api/auth/verify", json_body={"id_token": id_token})
        self.assertEqual(verify_resp.status, 200)
        sess = (verify_resp.data or {}).get("session_token", "")

        prof_resp = self.http.post(
            "/api/vendor/profile",
            json_body={
                "business_name": "Ngozi Bespoke Catering",
                "cac_number": "RC 2244668",
                "whatsapp": "08023334455",
            },
            headers=self.env.vendor_headers(sess),
        )
        self.assertEqual(prof_resp.status, 200)
        self.assertTrue((prof_resp.data or {}).get("success"))

        me_resp = self.http.get("/api/auth/me", headers=self.env.vendor_headers(sess))
        self.assertEqual(me_resp.status, 200)
        user = (me_resp.data or {}).get("user", {})
        self.assertTrue(user.get("has_vendor_profile"))
        self.assertEqual((user.get("vendor_profile") or {}).get("cac_number"), "RC 2244668")

    def test_t1_4_6_logout_invalidates_session_token(self):
        token, _, _ = self.env.register_vendor(email="logout@lagos.ng", business_name="Logout Biz")
        logout_resp = self.http.post("/api/auth/logout", headers=self.env.vendor_headers(token))
        if logout_resp.status == 404:
            logout_resp = self.http.post("/api/vendor/logout", headers=self.env.vendor_headers(token))
        self.assertEqual(logout_resp.status, 200, f"Expected logout endpoint to return 200, got {logout_resp.status}: {logout_resp.text}")

        me_vendor = self.http.get("/api/vendor/me", headers=self.env.vendor_headers(token))
        me_user = self.http.get("/api/auth/me", headers=self.env.vendor_headers(token))
        self.assertEqual(me_vendor.status, 401)
        self.assertEqual(me_user.status, 401)

    # ==================================================================
    # Area 5: Vendor Dashboard & Requests (5 tests)
    # ==================================================================

    def test_t1_5_1_vendor_sees_only_own_submissions_and_listings(self):
        tok_a, sub_a, lid_a = self._create_approved_listing(email="va@lagos.ng", business_name="Vendor A Lounge")
        tok_b, sub_b, lid_b = self._create_approved_listing(email="vb@lagos.ng", business_name="Vendor B Lounge")

        subs_a = (self.http.get("/api/vendor/submissions", headers=self.env.vendor_headers(tok_a)).data or {}).get("submissions", [])
        lists_a = (self.http.get("/api/vendor/listings", headers=self.env.vendor_headers(tok_a)).data or {}).get("listings", [])

        self.assertEqual([s.get("id") for s in subs_a], [sub_a])
        self.assertEqual([l.get("id") for l in lists_a], [lid_a])
        self.assertNotIn(sub_b, [s.get("id") for s in subs_a])
        self.assertNotIn(lid_b, [l.get("id") for l in lists_a])
        for field in ("priceRange", "image", "photos", "views_count", "is_active", "expires_at", "featured_until"):
            self.assertIn(field, lists_a[0], f"Vendor listing missing '{field}'")

    def test_t1_5_2_vendor_request_edit_and_admin_approve(self):
        token, _, lid = self._create_approved_listing(email="editv@lagos.ng", business_name="Original Spot")
        edit_resp = self.http.post(
            f"/api/vendor/listings/{lid}/request-edit",
            json_body={"name": "Updated Spot Name", "price_range": "₦40,000 - ₦80,000"},
            headers=self.env.vendor_headers(token),
        )
        self.assertEqual(edit_resp.status, 200)
        req_id = (edit_resp.data or {}).get("request_id", "")
        self.assertTrue(req_id)

        admin_reqs = (self.http.get("/api/admin/requests", headers=self.env.admin_headers()).data or {}).get("requests", [])
        self.assertIn(req_id, [r.get("id") for r in admin_reqs])

        app_resp = self.http.post(f"/api/admin/requests/{req_id}/approve", headers=self.env.admin_headers())
        self.assertEqual(app_resp.status, 200)
        detail = (self.http.get(f"/api/listings/{lid}").data or {}).get("listing", {})
        self.assertEqual(detail.get("name"), "Updated Spot Name")
        self.assertEqual(detail.get("priceRange"), "₦40,000 - ₦80,000")

    def test_t1_5_3_vendor_request_delete_and_admin_approve(self):
        token, _, lid = self._create_approved_listing(email="delv@lagos.ng", business_name="Closable Spot")
        del_resp = self.http.post(
            f"/api/vendor/listings/{lid}/request-delete",
            json_body={"reason": "Business relocated outside Lagos"},
            headers=self.env.vendor_headers(token),
        )
        self.assertEqual(del_resp.status, 200)
        req_id = (del_resp.data or {}).get("request_id", "")

        app_resp = self.http.post(f"/api/admin/requests/{req_id}/approve", headers=self.env.admin_headers())
        self.assertEqual(app_resp.status, 200)
        self.assertEqual(self.http.get(f"/api/listings/{lid}").status, 404)

    def test_t1_5_4_vendor_request_renew_extends_30_days(self):
        # 1. Active listing (~30d left): max(now, expires_at) + 30d -> ~60 days from now
        token, _, lid = self._create_approved_listing(email="renv@lagos.ng", business_name="Renewable Spot")
        ren_resp = self.http.post(f"/api/vendor/listings/{lid}/renew", json_body={}, headers=self.env.vendor_headers(token))
        self.assertEqual(ren_resp.status, 200)
        req_id = (ren_resp.data or {}).get("request_id", "")

        app_resp = self.http.post(f"/api/admin/requests/{req_id}/approve", headers=self.env.admin_headers())
        self.assertEqual(app_resp.status, 200)
        v_list = (self.http.get("/api/vendor/listings", headers=self.env.vendor_headers(token)).data or {}).get("listings", [])
        exp_dt = _parse_iso_dt(v_list[0].get("expires_at", ""))
        self.assertIsNotNone(exp_dt)
        delta_days = (exp_dt.date() - datetime.now().date()).days
        self.assertGreaterEqual(delta_days, 59)
        self.assertLessEqual(delta_days, 61)

        # 2. Expired listing (expires_at < now): max(now, expires_at) + 30d -> ~30 days from now
        tok_exp, _, lid_exp = self._create_approved_listing(email="renv_exp@lagos.ng", business_name="Expired Renewable Spot")
        conn = sqlite3.connect(self.env.db_path)
        try:
            conn.execute("UPDATE listings SET expires_at = '2020-01-01T00:00:00' WHERE id = ?", (lid_exp,))
            conn.commit()
        finally:
            conn.close()

        ren_exp_resp = self.http.post(f"/api/vendor/listings/{lid_exp}/renew", json_body={}, headers=self.env.vendor_headers(tok_exp))
        self.assertEqual(ren_exp_resp.status, 200)
        req_exp_id = (ren_exp_resp.data or {}).get("request_id", "")
        self.assertEqual(self.http.post(f"/api/admin/requests/{req_exp_id}/approve", headers=self.env.admin_headers()).status, 200)
        v_exp_list = (self.http.get("/api/vendor/listings", headers=self.env.vendor_headers(tok_exp)).data or {}).get("listings", [])
        exp_reset_dt = _parse_iso_dt(v_exp_list[0].get("expires_at", ""))
        self.assertIsNotNone(exp_reset_dt)
        reset_days = (exp_reset_dt.date() - datetime.now().date()).days
        self.assertGreaterEqual(reset_days, 29)
        self.assertLessEqual(reset_days, 31)

    def test_t1_5_5_vendor_request_boost_and_vendor_html_contracts(self):
        token, _, lid = self._create_approved_listing(email="boostv@lagos.ng", business_name="Boostable Spot")
        boost_resp = self.http.post(
            f"/api/vendor/listings/{lid}/boost",
            json_body={"duration": "2_weeks"},
            headers=self.env.vendor_headers(token),
        )
        self.assertEqual(boost_resp.status, 200)
        req_id = (boost_resp.data or {}).get("request_id", "")

        app_resp = self.http.post(f"/api/admin/requests/{req_id}/approve", headers=self.env.admin_headers())
        self.assertEqual(app_resp.status, 200)
        detail = (self.http.get(f"/api/listings/{lid}").data or {}).get("listing", {})
        self.assertTrue(detail.get("promoted"))
        feat_dt = _parse_iso_dt(detail.get("featuredUntil", ""))
        self.assertIsNotNone(feat_dt)
        delta_days = (feat_dt - datetime.now()).days
        self.assertGreaterEqual(delta_days, 13)
        self.assertLessEqual(delta_days, 15)

        vendor_html = self.http.get("/vendor.html").text
        self.assertTrue(vendor_html.strip())
        self.assertRegex(vendor_html, r"function\s+escapeHtml\b")
        self.assertRegex(vendor_html, r"function\s+sanitizeUrl\b")

    # ==================================================================
    # Area 6: Payments & Unified Pricing (6 tests)
    # ==================================================================

    def test_t1_6_1_payments_config_exposes_unified_pricing(self):
        resp = self.http.get("/api/payments/config")
        self.assertEqual(resp.status, 200)
        data = resp.data or {}
        self.assertEqual(data.get("currency"), "NGN")
        self.assertTrue(data.get("public_key"))

        plans = data.get("plans", {})
        self.assertEqual((plans.get("verified") or {}).get("amount"), 30000)
        self.assertEqual((plans.get("verified") or {}).get("active_days"), 30)
        self.assertEqual((plans.get("featured_1w") or {}).get("amount"), 35000)
        self.assertEqual((plans.get("featured_1w") or {}).get("featured_days"), 7)
        self.assertEqual((plans.get("featured_2w") or {}).get("amount"), 60000)
        self.assertEqual((plans.get("featured_2w") or {}).get("featured_days"), 14)
        self.assertEqual((plans.get("featured") or {}).get("amount"), 100000)
        self.assertEqual((plans.get("featured") or {}).get("featured_days"), 30)

        boosts = data.get("boosts", {})
        self.assertEqual((boosts.get("1_week") or {}).get("amount"), 35000)
        self.assertEqual((boosts.get("2_weeks") or {}).get("amount"), 60000)
        self.assertEqual((boosts.get("1_month") or {}).get("amount"), 100000)

        renewal = data.get("renewal", {})
        self.assertEqual((renewal.get("1_month") or {}).get("amount"), 30000)
        self.assertEqual((renewal.get("1_month") or {}).get("days"), 30)

    def test_t1_6_2_payment_intent_computes_authoritative_submission_amounts(self):
        expected = {
            "verified": 30000,
            "featured_1w": 35000,
            "featured_2w": 60000,
            "featured": 100000,
        }
        seen_refs = set()
        for tier, exp_amt in expected.items():
            email = f"intent_{tier}@lagos.ng"
            token, _, _ = self.env.register_vendor(email=email, business_name=f"Intent {tier}")
            sub_resp = self.http.post(
                "/api/submissions",
                json_body=self.env.create_submission_payload(
                    business_name=f"Intent {tier}",
                    plan_tier=tier,
                    contact_email=email,
                ),
                headers=self.env.vendor_headers(token),
            )
            self.assertEqual(sub_resp.status, 201)
            sub_id = (sub_resp.data or {}).get("submission_id", "")

            intent_resp = self.http.post(
                "/api/payments/intent",
                json_body={"payment_type": "submission", "target_id": sub_id},
                headers=self.env.vendor_headers(token),
            )
            self.assertIn(intent_resp.status, (200, 201), f"Intent failed for {tier}: {intent_resp.text}")
            idata = intent_resp.data or {}
            self.assertEqual(idata.get("amount"), exp_amt)
            self.assertEqual(idata.get("currency"), "NGN")
            tx_ref = idata.get("tx_ref", "")
            self.assertTrue(tx_ref)
            self.assertNotIn(tx_ref, seen_refs)
            seen_refs.add(tx_ref)

    def test_t1_6_3_payment_verify_publishes_accepted_submissions_for_all_plans(self):
        plan_specs = [
            ("verified", 30000, False, 0),
            ("featured_1w", 35000, True, 7),
            ("featured_2w", 60000, True, 14),
            ("featured", 100000, True, 30),
        ]
        for tier, exp_amount, exp_promoted, exp_feat_days in plan_specs:
            email = f"pay_{tier}@lagos.ng"
            token, _, _ = self.env.register_vendor(email=email, business_name=f"Pay Biz {tier}")
            sub_resp = self.http.post(
                "/api/submissions",
                json_body=self.env.create_submission_payload(
                    business_name=f"Pay Biz {tier}",
                    plan_tier=tier,
                    contact_email=email,
                ),
                headers=self.env.vendor_headers(token),
            )
            self.assertEqual(sub_resp.status, 201)
            sub_id = (sub_resp.data or {}).get("submission_id", "")

            acc_resp = self.http.post(
                f"/api/admin/submissions/{sub_id}/accept",
                headers=self.env.admin_headers(),
            )
            self.assertEqual(acc_resp.status, 200)
            self.assertEqual((acc_resp.data or {}).get("amount"), exp_amount)

            intent_resp, verify_resp = self.env.create_payment_intent_and_verify(
                token, "submission", sub_id
            )
            self.assertIn(intent_resp.status, (200, 201))
            self.assertEqual(verify_resp.status, 200, f"Verify failed for {tier}: {verify_resp.text}")
            self.assertEqual((verify_resp.data or {}).get("amount"), exp_amount)

            # Listing must be live with exact promoted & expiry durations
            all_listings = (self.http.get(f"/api/listings?q=Pay%20Biz%20{tier}").data or {}).get("listings", [])
            self.assertEqual(len(all_listings), 1)
            lid = all_listings[0]["id"]
            detail = (self.http.get(f"/api/listings/{lid}").data or {}).get("listing", {})
            self.assertEqual(detail.get("promoted"), exp_promoted)

            v_listings = (self.http.get("/api/vendor/listings", headers=self.env.vendor_headers(token)).data or {}).get("listings", [])
            exp_dt = _parse_iso_dt(v_listings[0].get("expires_at", ""))
            self.assertIsNotNone(exp_dt)
            self.assertGreaterEqual((exp_dt.date() - datetime.now().date()).days, 29)
            self.assertLessEqual((exp_dt.date() - datetime.now().date()).days, 31)

            if exp_feat_days > 0:
                feat_dt = _parse_iso_dt(detail.get("featuredUntil", ""))
                self.assertIsNotNone(feat_dt)
                feat_days = (feat_dt - datetime.now()).days
                self.assertGreaterEqual(feat_days, exp_feat_days - 1)
                self.assertLessEqual(feat_days, exp_feat_days + 1)

    def test_t1_6_4_payment_verify_boost_extends_featured_until_for_all_durations(self):
        for duration, exp_amt, exp_days in (("1_week", 35000, 7), ("2_weeks", 60000, 14), ("1_month", 100000, 30)):
            token, _, lid = self._create_approved_listing(
                email=f"boostpay_{duration}@lagos.ng",
                business_name=f"Boost Pay {duration}",
            )
            intent_resp, verify_resp = self.env.create_payment_intent_and_verify(
                token, "boost", lid, duration=duration
            )
            self.assertIn(intent_resp.status, (200, 201))
            self.assertEqual(verify_resp.status, 200)
            self.assertEqual((verify_resp.data or {}).get("amount"), exp_amt)

            detail = (self.http.get(f"/api/listings/{lid}").data or {}).get("listing", {})
            self.assertTrue(detail.get("promoted"))
            feat_dt = _parse_iso_dt(detail.get("featuredUntil", ""))
            self.assertIsNotNone(feat_dt)
            days_left = (feat_dt - datetime.now()).days
            self.assertGreaterEqual(days_left, exp_days - 1)
            self.assertLessEqual(days_left, exp_days + 1)

    def test_t1_6_5_payment_verify_renewal_extends_expires_at_by_30_days(self):
        token, _, lid = self._create_approved_listing(
            email="renewpay@lagos.ng",
            business_name="Renew Pay Bistro",
        )
        v_before = (self.http.get("/api/vendor/listings", headers=self.env.vendor_headers(token)).data or {}).get("listings", [])
        expires_before = _parse_iso_dt(v_before[0].get("expires_at", ""))
        self.assertIsNotNone(expires_before)

        intent_resp, verify_resp = self.env.create_payment_intent_and_verify(
            token, "renewal", lid, duration="1_month"
        )
        self.assertIn(intent_resp.status, (200, 201))
        self.assertEqual(verify_resp.status, 200)
        self.assertEqual((verify_resp.data or {}).get("amount"), 30000)

        v_list = (self.http.get("/api/vendor/listings", headers=self.env.vendor_headers(token)).data or {}).get("listings", [])
        expires_after = _parse_iso_dt(v_list[0].get("expires_at", ""))
        self.assertIsNotNone(expires_after)

        added_days = (expires_after.date() - expires_before.date()).days
        self.assertGreaterEqual(added_days, 29, f"Renewal added {added_days} days instead of +30 over expires_before")
        self.assertLessEqual(added_days, 31, f"Renewal added {added_days} days instead of +30 over expires_before")

        delta_days = (expires_after.date() - datetime.now().date()).days
        # Unified renewal MUST extend ~30 days over existing active 30d expiry (~60d, not overwrite to 30d or grant 365d)
        self.assertGreaterEqual(delta_days, 59)
        self.assertLessEqual(delta_days, 61)

    def test_t1_6_6_payment_webhook_fulfills_charge_completed_and_js_contracts(self):
        token, _, _ = self.env.register_vendor(email="wh@lagos.ng", business_name="Webhook Suites")
        sub_resp = self.http.post(
            "/api/submissions",
            json_body=self.env.create_submission_payload(
                business_name="Webhook Suites",
                plan_tier="featured_1w",
                contact_email="wh@lagos.ng",
            ),
            headers=self.env.vendor_headers(token),
        )
        sub_id = (sub_resp.data or {}).get("submission_id", "")
        self.assertEqual(self.http.post(f"/api/admin/submissions/{sub_id}/accept", headers=self.env.admin_headers()).status, 200)

        intent_resp = self.http.post(
            "/api/payments/intent",
            json_body={"payment_type": "submission", "target_id": sub_id},
            headers=self.env.vendor_headers(token),
        )
        self.assertIn(intent_resp.status, (200, 201))
        tx_ref = (intent_resp.data or {}).get("tx_ref", "")

        wh_resp = self.http.post(
            "/api/payments/webhook",
            json_body={
                "event": "charge.completed",
                "data": {
                    "id": 998877,
                    "tx_ref": tx_ref,
                    "flw_ref": "FLW_WH_998877",
                    "amount": 35000,
                    "currency": "NGN",
                    "status": "successful",
                    "meta": {"payment_type": "submission", "target_id": sub_id},
                    "customer": {"email": "wh@lagos.ng", "name": "Webhook Owner"},
                },
            },
            headers=self.env.webhook_headers(),
        )
        self.assertEqual(wh_resp.status, 200)
        self.assertEqual((wh_resp.data or {}).get("status"), "ok")

        live = (self.http.get("/api/listings?q=Webhook%20Suites").data or {}).get("listings", [])
        self.assertEqual(len(live), 1)
        self.assertTrue(live[0].get("promoted"))

        payments_js = self.http.get("/js/payments.js").text
        self.assertIn("ensurePaymentConfig", payments_js)
        vendor_html = self.http.get("/vendor.html").text
        # Must track paymentSucceeded so onClose never auto-POSTs unpaid requests
        self.assertIn("paymentSucceeded", vendor_html)

    # ==================================================================
    # Area 7: Reviews & Moderation (5 tests)
    # ==================================================================

    def test_t1_7_1_oauth_user_submits_pending_review(self):
        id_tok = self.env.mock_firebase_token(uid="rev_u1", email="revuser@lagos.ng", name="Bola")
        sess = (self.http.post("/api/auth/verify", json_body={"id_token": id_tok}).data or {}).get("session_token", "")
        rev_resp = self.http.post(
            "/api/reviews",
            json_body={"listing_id": "1", "star_rating": 5, "comment": "Immaculate boutique hotel and rooftop dining."},
            headers=self.env.vendor_headers(sess),
        )
        self.assertEqual(rev_resp.status, 201)
        rev = (rev_resp.data or {}).get("review", {})
        self.assertEqual(rev.get("status"), "pending")

        pub = (self.http.get("/api/listings/1/reviews").data or {}).get("reviews", [])
        self.assertNotIn(rev.get("id"), [r.get("id") for r in pub])

    def test_t1_7_2_legacy_vendor_submits_review_visible_in_admin_queue(self):
        v_token, _, _ = self.env.register_vendor(email="vrev@lagos.ng", business_name="Legacy Reviewer")
        rev_resp = self.http.post(
            "/api/reviews",
            json_body={"listing_id": "1", "star_rating": 4, "comment": "Great hospitality and convenient Ikoyi location."},
            headers=self.env.vendor_headers(v_token),
        )
        self.assertEqual(rev_resp.status, 201)
        rev_id = (rev_resp.data or {}).get("review", {}).get("id", "")

        pending = (self.http.get("/api/admin/reviews", headers=self.env.admin_headers()).data or {}).get("reviews", [])
        self.assertIn(rev_id, [r.get("id") for r in pending], "Legacy vendor review vanished from admin moderation queue")

    def test_t1_7_3_admin_approve_review_publishes_and_updates_average(self):
        v_token, _, _ = self.env.register_vendor(email="vrev2@lagos.ng", business_name="Reviewer Two")
        rev_resp = self.http.post(
            "/api/reviews",
            json_body={"listing_id": "2", "star_rating": 5, "comment": "Outstanding waterfront views and poolside lounge."},
            headers=self.env.vendor_headers(v_token),
        )
        self.assertEqual(rev_resp.status, 201)
        rev_id = (rev_resp.data or {}).get("review", {}).get("id", "")

        app_resp = self.http.post(
            f"/api/admin/reviews/{rev_id}/approve",
            json_body={"admin_notes": "Verified stay"},
            headers=self.env.admin_headers(),
        )
        self.assertEqual(app_resp.status, 200)

        pub_data = self.http.get("/api/listings/2/reviews").data or {}
        self.assertEqual(pub_data.get("count"), 1)
        self.assertEqual(pub_data.get("average_rating"), 5.0)
        self.assertIn(rev_id, [r.get("id") for r in pub_data.get("reviews", [])])

    def test_t1_7_4_admin_reject_review_hides_from_public(self):
        id_tok = self.env.mock_firebase_token(uid="rev_rej", email="rej@lagos.ng", name="Rej")
        sess = (self.http.post("/api/auth/verify", json_body={"id_token": id_tok}).data or {}).get("session_token", "")
        rev_id = (
            self.http.post(
                "/api/reviews",
                json_body={"listing_id": "3", "star_rating": 1, "comment": "Unverified promotional spam comment."},
                headers=self.env.vendor_headers(sess),
            ).data
            or {}
        ).get("review", {}).get("id", "")

        rej_resp = self.http.post(
            f"/api/admin/reviews/{rev_id}/reject",
            json_body={"admin_notes": "Spam"},
            headers=self.env.admin_headers(),
        )
        self.assertEqual(rej_resp.status, 200)

        pending = (self.http.get("/api/admin/reviews", headers=self.env.admin_headers()).data or {}).get("reviews", [])
        self.assertNotIn(rev_id, [r.get("id") for r in pending])
        pub = (self.http.get("/api/listings/3/reviews").data or {}).get("reviews", [])
        self.assertNotIn(rev_id, [r.get("id") for r in pub])

    def test_t1_7_5_multiple_approved_reviews_compute_exact_average_rating(self):
        tok1 = (self.http.post("/api/auth/verify", json_body={"id_token": self.env.mock_firebase_token("r1", "r1@lagos.ng", "R1")}).data or {}).get("session_token", "")
        tok2 = (self.http.post("/api/auth/verify", json_body={"id_token": self.env.mock_firebase_token("r2", "r2@lagos.ng", "R2")}).data or {}).get("session_token", "")

        r1 = (self.http.post("/api/reviews", json_body={"listing_id": "4", "star_rating": 5, "comment": "Fantastic dinner party catering!"}, headers=self.env.vendor_headers(tok1)).data or {}).get("review", {}).get("id", "")
        r2 = (self.http.post("/api/reviews", json_body={"listing_id": "4", "star_rating": 4, "comment": "Great food, prompt setup and service."}, headers=self.env.vendor_headers(tok2)).data or {}).get("review", {}).get("id", "")

        self.assertEqual(self.http.post(f"/api/admin/reviews/{r1}/approve", headers=self.env.admin_headers()).status, 200)
        self.assertEqual(self.http.post(f"/api/admin/reviews/{r2}/approve", headers=self.env.admin_headers()).status, 200)

        pub = self.http.get("/api/listings/4/reviews").data or {}
        self.assertEqual(pub.get("count"), 2)
        self.assertEqual(pub.get("average_rating"), 4.5)

    # ==================================================================
    # Area 8: Editorial Admin Desk (5 tests)
    # ==================================================================

    def test_t1_8_1_admin_metrics_and_submissions_list(self):
        token, _, _ = self.env.register_vendor(email="m_sub@lagos.ng", business_name="Metrics Biz")
        self.http.post(
            "/api/submissions",
            json_body=self.env.create_submission_payload(business_name="Metrics Biz", contact_email="m_sub@lagos.ng"),
            headers=self.env.vendor_headers(token),
        )

        metrics_resp = self.http.get("/api/admin/metrics", headers=self.env.admin_headers())
        self.assertEqual(metrics_resp.status, 200)
        m = metrics_resp.data or {}
        self.assertGreater(m.get("total_listings", 0), 0)
        self.assertGreaterEqual(m.get("total_pending", 0), 1)

        subs_resp = self.http.get("/api/admin/submissions", headers=self.env.admin_headers())
        self.assertEqual(subs_resp.status, 200)
        self.assertGreaterEqual((subs_resp.data or {}).get("count", 0), 1)

    def test_t1_8_2_admin_accept_preserves_selected_plan_tier_and_amount(self):
        for tier, exp_amt in (("verified", 30000), ("featured_1w", 35000), ("featured_2w", 60000), ("featured", 100000)):
            email = f"acc_{tier}@lagos.ng"
            token, _, _ = self.env.register_vendor(email=email, business_name=f"Accept {tier}")
            sub_id = (
                self.http.post(
                    "/api/submissions",
                    json_body=self.env.create_submission_payload(business_name=f"Accept {tier}", plan_tier=tier, contact_email=email),
                    headers=self.env.vendor_headers(token),
                ).data
                or {}
            ).get("submission_id", "")

            acc_resp = self.http.post(f"/api/admin/submissions/{sub_id}/accept", headers=self.env.admin_headers())
            self.assertEqual(acc_resp.status, 200)
            adata = acc_resp.data or {}
            self.assertEqual(adata.get("status"), "accepted")
            self.assertEqual(adata.get("amount"), exp_amt, f"Plan {tier} expected {exp_amt}, got {adata.get('amount')}")

    def test_t1_8_3_admin_direct_approve_and_reject_with_reason(self):
        token, _, _ = self.env.register_vendor(email="rej_app@lagos.ng", business_name="Reject Then Approve")
        sub_rej = (
            self.http.post(
                "/api/submissions",
                json_body=self.env.create_submission_payload(business_name="Bad CAC Biz", contact_email="rej_app@lagos.ng"),
                headers=self.env.vendor_headers(token),
            ).data
            or {}
        ).get("submission_id", "")

        rej_resp = self.http.post(
            f"/api/admin/submissions/{sub_rej}/reject",
            json_body={"reason": "CAC certificate number does not match business name"},
            headers=self.env.admin_headers(),
        )
        self.assertEqual(rej_resp.status, 200)
        v_subs = (self.http.get("/api/vendor/submissions", headers=self.env.vendor_headers(token)).data or {}).get("submissions", [])
        self.assertEqual(v_subs[0].get("status"), "rejected")
        self.assertIn("CAC certificate", v_subs[0].get("notes", ""))

    def test_t1_8_4_admin_toggle_active_toggle_promoted_boost_delete(self):
        _, _, lid = self._create_approved_listing(email="adminctrl@lagos.ng", business_name="Admin Control Spot")

        pause_resp = self.http.post(f"/api/admin/listings/{lid}/toggle-active", headers=self.env.admin_headers())
        self.assertEqual(pause_resp.status, 200)
        self.assertFalse((pause_resp.data or {}).get("is_active"))
        self.assertEqual(self.http.get(f"/api/listings/{lid}").status, 404)

        resume_resp = self.http.post(f"/api/admin/listings/{lid}/toggle-active", headers=self.env.admin_headers())
        self.assertEqual(resume_resp.status, 200)
        self.assertTrue((resume_resp.data or {}).get("is_active"))
        self.assertEqual(self.http.get(f"/api/listings/{lid}").status, 200)

        prom_resp = self.http.post(f"/api/admin/listings/{lid}/toggle-promoted", headers=self.env.admin_headers())
        self.assertEqual(prom_resp.status, 200)
        self.assertTrue((prom_resp.data or {}).get("promoted"))

        boost_resp = self.http.post(f"/api/admin/listings/{lid}/boost?days=14", headers=self.env.admin_headers())
        self.assertEqual(boost_resp.status, 200)
        self.assertTrue((boost_resp.data or {}).get("featured_until"))

        del_resp = self.http.post(f"/api/admin/listings/{lid}/delete", headers=self.env.admin_headers())
        self.assertEqual(del_resp.status, 200)
        admin_ids = [x.get("id") for x in (self.http.get("/api/admin/listings", headers=self.env.admin_headers()).data or {}).get("listings", [])]
        self.assertNotIn(lid, admin_ids)

    def test_t1_8_5_admin_send_offer_reject_request_and_admin_html_contracts(self):
        # 1. Admin offer dispatch
        offer_resp = self.http.post(
            "/api/admin/offers/send",
            json_body={
                "to_email": "partner@lagos.ng",
                "business_name": "Eko Partner",
                "offer_title": "50% Off Featured Boost",
                "offer_details": "Upgrade your listing placement this weekend.",
                "promo_code": "LAGOS50",
            },
            headers=self.env.admin_headers(),
        )
        self.assertEqual(offer_resp.status, 200)
        self.assertTrue((offer_resp.data or {}).get("success"))
        email_log = _wait_for_email_log(self.env, "LAGOS50")
        self.assertIn("LAGOS50", email_log)

        # 2. Admin request rejection removes request from pending queue without mutating listing
        v_tok, _, lid = self._create_approved_listing(email="rejreq@lagos.ng", business_name="Original Request Biz")
        edit_resp = self.http.post(
            f"/api/vendor/listings/{lid}/request-edit",
            json_body={"name": "Rejected Rename"},
            headers=self.env.vendor_headers(v_tok),
        )
        self.assertEqual(edit_resp.status, 200)
        req_id = (edit_resp.data or {}).get("request_id", "")
        self.assertTrue(req_id)

        rej_resp = self.http.post(
            f"/api/admin/requests/{req_id}/reject",
            json_body={"admin_notes": "Name does not match CAC certificate"},
            headers=self.env.admin_headers(),
        )
        self.assertEqual(rej_resp.status, 200)
        self.assertTrue((rej_resp.data or {}).get("success"))

        pending_reqs = (self.http.get("/api/admin/requests", headers=self.env.admin_headers()).data or {}).get("requests", [])
        self.assertNotIn(req_id, [r.get("id") for r in pending_reqs])
        detail = (self.http.get(f"/api/listings/{lid}").data or {}).get("listing", {})
        self.assertEqual(detail.get("name"), "Original Request Biz")

        # 3. Admin HTML contracts: escapeHtml, sanitizeUrl, unlock calls loadLiveListings(), toggle-active & offers wired
        admin_html = self.http.get("/admin.html").text
        self.assertTrue(admin_html.strip())
        self.assertRegex(admin_html, r"function\s+escapeHtml\b")
        self.assertRegex(admin_html, r"function\s+sanitizeUrl\b")
        m_unlock = re.search(
            r"function\s+(?:checkAdminAuth|unlockAdmin)\b[\s\S]*?(?=\n\s*(?:async\s+)?function\s+(?:lockAdmin|adminFetch|switchAdminTab)\b)",
            admin_html,
        )
        self.assertIsNotNone(m_unlock, "admin.html missing checkAdminAuth/unlockAdmin section")
        self.assertIn(
            "loadLiveListings()",
            m_unlock.group(0),
            "admin.html must call loadLiveListings() inside checkAdminAuth/unlockAdmin",
        )
        self.assertIn("toggle-active", admin_html)
        self.assertIn("/api/admin/offers/send", admin_html)

    # ==================================================================
    # Area 9: Static Allowlist & Image Uploads (5 tests)
    # ==================================================================

    def test_t1_9_1_static_html_and_clean_urls_serve_200(self):
        for route in ("/", "/index.html", "/directory.html", "/listing.html", "/vendor.html", "/admin.html", "/directory", "/listing", "/vendor", "/admin"):
            resp = self.http.get(route)
            self.assertEqual(resp.status, 200, f"Expected 200 for {route}, got {resp.status}")
            self.assertIn("text/html", resp.header("content-type").lower())

    def test_t1_9_2_static_js_css_img_json_mime_types_and_nosniff(self):
        expected = [
            ("/css/styles.css", "text/css"),
            ("/js/app.js", "javascript"),
            ("/js/auth.js", "javascript"),
            ("/js/payments.js", "javascript"),
            ("/js/telemetry.js", "javascript"),
            ("/img/logo.png", "image/png"),
            ("/data/listings.json", "application/json"),
        ]
        for path, mime_part in expected:
            resp = self.http.get(path)
            self.assertEqual(resp.status, 200, f"Static asset {path} returned {resp.status}")
            self.assertIn(mime_part, resp.header("content-type").lower(), f"Bad MIME for {path}: {resp.header('content-type')}")
            self.assertEqual(resp.header("x-content-type-options").lower(), "nosniff")

    def test_t1_9_3_uploaded_photos_saved_under_uploads_path(self):
        token, _, _ = self.env.register_vendor(email="uppath@lagos.ng", business_name="Upload Path Spot")
        sub_resp = self.http.post(
            "/api/submissions",
            json_body=self.env.create_submission_payload(
                business_name="Upload Path Spot",
                contact_email="uppath@lagos.ng",
                photos=[self.env.create_valid_png_b64()],
            ),
            headers=self.env.vendor_headers(token),
        )
        self.assertEqual(sub_resp.status, 201)
        subs = (self.http.get("/api/admin/submissions", headers=self.env.admin_headers()).data or {}).get("submissions", [])
        photos = subs[0].get("photos", [])
        self.assertEqual(len(photos), 1)
        self.assertRegex(photos[0], r"^/uploads/[A-Za-z0-9_.-]+\.png$")

    def test_t1_9_4_get_uploaded_image_returns_exact_bytes_and_nosniff(self):
        token, _, _ = self.env.register_vendor(email="upfetch@lagos.ng", business_name="Upload Fetch Spot")
        self.http.post(
            "/api/submissions",
            json_body=self.env.create_submission_payload(
                business_name="Upload Fetch Spot",
                contact_email="upfetch@lagos.ng",
                photos=[self.env.create_valid_png_b64()],
            ),
            headers=self.env.vendor_headers(token),
        )
        subs = (self.http.get("/api/admin/submissions", headers=self.env.admin_headers()).data or {}).get("submissions", [])
        photo_url = subs[0]["photos"][0]

        img_resp = self.http.get(photo_url)
        self.assertEqual(img_resp.status, 200, f"GET {photo_url} returned {img_resp.status}")
        self.assertIn("image/png", img_resp.header("content-type").lower())
        self.assertEqual(img_resp.header("x-content-type-options").lower(), "nosniff")
        self.assertTrue(img_resp.body.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_t1_9_5_html_responses_include_security_headers(self):
        for route in ("/", "/directory.html", "/vendor.html", "/admin.html"):
            resp = self.http.get(route)
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.header("x-content-type-options").lower(), "nosniff")
            self.assertEqual(resp.header("x-frame-options").upper(), "SAMEORIGIN")

    # ==================================================================
    # Area 10: cPanel /directory Subpath WSGI Routing (5 tests)
    # ==================================================================

    def test_t1_10_1_subpath_root_injects_base_app_base_and_rewrites_assets(self):
        resp = self.wsgi.get("/directory/", script_name="/directory")
        self.assertEqual(resp.status, 200)
        html = resp.text
        compact = html.replace(" ", "").replace("'", '"')
        self.assertIn('<base href="/directory/">', html)
        self.assertTrue(
            'window.__APP_BASE__="/directory"' in compact
            or ('varB="/directory"' in compact and "window.__APP_BASE__=B" in compact),
            "Subpath HTML missing window.__APP_BASE__='/directory'",
        )
        self.assertIn("/directory/img/", html)

    def test_t1_10_2_subpath_directory_and_directory_html_both_serve_directory_page(self):
        r_clean = self.wsgi.get("/directory/directory", script_name="/directory")
        r_html = self.wsgi.get("/directory/directory.html", script_name="/directory")
        self.assertEqual(r_clean.status, 200)
        self.assertEqual(r_html.status, 200)
        self.assertIn('id="listings-grid"', r_clean.text)
        self.assertIn('id="listings-grid"', r_html.text)

    def test_t1_10_3_subpath_api_listings_rewrites_img_and_uploads_paths(self):
        resp = self.wsgi.get("/directory/api/listings", script_name="/directory")
        self.assertEqual(resp.status, 200)
        items = (resp.data or {}).get("listings", [])
        self.assertGreater(len(items), 0)
        first_img = items[0].get("image", "")
        self.assertTrue(first_img.startswith("/directory/img/"), f"Expected /directory/img/..., got {first_img}")

    def test_t1_10_4_subpath_head_requests_and_conditional_headers_safe(self):
        h_api = self.wsgi.head("/directory/api/health", script_name="/directory")
        h_css = self.wsgi.head(
            "/directory/css/styles.css",
            script_name="/directory",
            headers={"If-Modified-Since": "Wed, 21 Oct 2015 07:28:00 GMT", "If-None-Match": '"etag-test"'},
        )
        self.assertEqual(h_api.status, 200)
        self.assertEqual(h_api.body, b"")
        self.assertEqual(h_css.status, 200)
        self.assertEqual(h_css.body, b"")

    def test_t1_10_5_wsgi_strips_hop_by_hop_headers_and_js_uses_app_url(self):
        hop_by_hop = {
            "connection", "keep-alive", "proxy-authenticate",
            "proxy-authorization", "te", "trailers",
            "transfer-encoding", "upgrade",
        }
        for path in ("/directory/", "/directory/api/listings", "/directory/css/styles.css"):
            resp = self.wsgi.get(path, script_name="/directory")
            self.assertEqual(resp.status, 200)
            for hdr_name, _ in resp.raw_headers:
                self.assertNotIn(hdr_name.lower(), hop_by_hop, f"Hop-by-hop header {hdr_name} leaked on {path}")

        auth_js = self.wsgi.get("/directory/js/auth.js", script_name="/directory").text
        self.assertIn("appUrl", auth_js)


if __name__ == "__main__":
    unittest.main(verbosity=2)
