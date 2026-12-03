"""
Comprehensive Milestone 2 (Items 7-12) Unit & Integration Tests:
- SQLite PRAGMA foreign_keys, indexes, cascade deletes, active/expiry/featured_until enforcement
- Payment intents, idempotent approval/fulfillment, webhook-before-verify race, 30-day unified renewals
- Supabase sync payload parity & fail-safe syncs
- Vendor ownership isolation, upsert_user takeover protection, get_recent_submission window/status
- Unified user/vendor review queries & PII stripping
- Validators, Flutterwave verification/URLError gating, Email escaping/30d copy/test-mode guards, RateLimiter thread-safety & bounds
"""
import json
import os
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from server import config
from server import db as db_mod
from server import email_service
from server import flutterwave
from server import rate_limiter
from server import validators


class _TempDBTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp_dir = tempfile.TemporaryDirectory()
        self.temp_db_path = os.path.join(self._tmp_dir.name, "test_m2.db")
        self._db_patch = patch.object(db_mod, "DB_PATH", self.temp_db_path)
        self._cfg_patch = patch.object(config, "DB_PATH", self.temp_db_path)
        self._env_patch = patch.dict(os.environ, {"LAGOS_TEST_MODE": "1"})
        self._db_patch.start()
        self._cfg_patch.start()
        self._env_patch.start()
        db_mod.init_db()

    def tearDown(self):
        self._env_patch.stop()
        self._cfg_patch.stop()
        self._db_patch.stop()
        self._tmp_dir.cleanup()


class TestItem7SQLiteHygieneAndExpiry(_TempDBTestCase):
    def test_foreign_keys_enabled_and_required_indexes_exist(self):
        conn = db_mod.get_connection()
        try:
            fk = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
            self.assertEqual(fk, 1)

            indexes = {
                row["name"]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
            }
            expected_indexes = {
                "idx_listings_active_cat_area_promo",
                "idx_listings_owner_email",
                "idx_listings_owner_email_lower",
                "idx_submissions_email_status_created",
                "idx_reviews_listing_status",
                "idx_payments_tx_ref_target",
                "idx_payments_transaction_id",
                "idx_listing_requests_listing_status",
                "idx_sessions_vendor_id",
                "idx_payment_intents_target_type",
            }
            self.assertTrue(expected_indexes.issubset(indexes), f"Missing indexes: {expected_indexes - indexes}")
            self.assertFalse(any("token_hash" in idx for idx in indexes))
        finally:
            conn.close()

    def test_delete_listing_and_request_delete_clean_up_dependents_under_fk(self):
        user = db_mod.upsert_user("uid-del-1", "reviewer@example.com", "Reviewer")
        db_mod.create_review(user["id"], "2", 5, "Great place to stay in Lagos!")
        db_mod.save_review_subscriber("2", "+2348012345678")

        self.assertTrue(db_mod.delete_listing("2"))
        self.assertIsNone(db_mod.get_listing_by_id("2"))

        # Test request-delete on another seeded listing ("3")
        db_mod.create_review(user["id"], "3", 4, "Lovely food and great vibes.")
        db_mod.save_review_subscriber("3", "+2348099998888")
        req_id = db_mod.create_vendor_request("3", "delete", "owner@example.com", "+2348000000000", {"reason": "Closed"})
        ok, err = db_mod.resolve_vendor_request(req_id, "approve")
        self.assertTrue(ok, err)
        self.assertIsNone(db_mod.get_listing_by_id("3"))

    def test_active_expires_at_and_featured_until_enforcement(self):
        past_date = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y-%m-%d")
        past_iso = (datetime.now(timezone.utc) - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        future_date = (datetime.now(timezone.utc) + timedelta(days=20)).strftime("%Y-%m-%d")
        future_iso = (datetime.now(timezone.utc) + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")

        conn = db_mod.get_connection()
        try:
            conn.execute(
                "INSERT INTO listings (id, name, category, area, description, is_active, expires_at, promoted, featured_until) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("paused-1", "Paused Spot", "hotel", "Ikoyi", "Paused description", 0, future_date, 1, future_iso),
            )
            conn.execute(
                "INSERT INTO listings (id, name, category, area, description, is_active, expires_at, promoted, featured_until) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("expired-1", "Expired Spot", "hotel", "Ikoyi", "Expired description", 1, past_date, 0, ""),
            )
            conn.execute(
                "INSERT INTO listings (id, name, category, area, description, is_active, expires_at, promoted, featured_until) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("expired-boost-1", "Expired Boost Spot", "hotel", "Ikoyi", "Expired boost description", 1, future_date, 1, past_iso),
            )
            conn.commit()
        finally:
            conn.close()

        public_ids = {item["id"] for item in db_mod.query_listings()}
        self.assertNotIn("paused-1", public_ids)
        self.assertNotIn("expired-1", public_ids)
        self.assertIn("expired-boost-1", public_ids)

        self.assertIsNone(db_mod.get_listing_by_id("paused-1"))
        self.assertIsNone(db_mod.get_listing_by_id("expired-1"))

        eb = db_mod.get_listing_by_id("expired-boost-1")
        self.assertIsNotNone(eb)
        self.assertFalse(eb["promoted"])
        self.assertFalse(eb["featured"])
        self.assertEqual(eb["featuredUntil"], "")

        featured_ids = {item["id"] for item in db_mod.query_listings(featured_only=True)}
        self.assertNotIn("expired-boost-1", featured_ids)

        admin_ids = {item["id"] for item in db_mod.get_all_admin_listings()}
        self.assertIn("paused-1", admin_ids)
        self.assertIn("expired-1", admin_ids)

        # toggle_listing_promoted on expired boost should promote immediately and clear stale featured_until
        new_state = db_mod.toggle_listing_promoted("expired-boost-1")
        self.assertEqual(new_state, 1)
        eb_after = db_mod.get_listing_by_id("expired-boost-1")
        self.assertTrue(eb_after["promoted"])
        self.assertEqual(eb_after["featuredUntil"], "")


class TestItem8PaymentsIntentsAndIdempotency(_TempDBTestCase):
    def _insert_sub(self, plan_tier="verified", status="pending", email="vendor@example.com"):
        return db_mod.insert_submission({
            "business_name": f"Test Biz {plan_tier}",
            "rc_number": "RC 1849201",
            "category": "restaurant",
            "area": "Ikoyi",
            "description": "Authentic dining experience in Ikoyi.",
            "price_range": "₦20,000",
            "whatsapp": "+2348031234567",
            "instagram": "testbiz",
            "plan_tier": plan_tier,
            "contact_name": "Tunde",
            "contact_email": email,
        })

    def test_authoritative_payment_spec_all_types_and_tiers(self):
        expected_plans = {
            "verified": (30000.0, 30, 0, False),
            "standard": (30000.0, 30, 0, False),
            "featured_1w": (35000.0, 30, 7, True),
            "featured_2w": (60000.0, 30, 14, True),
            "featured": (100000.0, 30, 30, True),
            "featured_1m": (100000.0, 30, 30, True),
        }
        for plan, (amt, act_d, feat_d, promo) in expected_plans.items():
            sub_id = self._insert_sub(plan_tier=plan)
            spec, err = db_mod.compute_authoritative_payment_spec("submission", sub_id)
            self.assertIsNone(err)
            self.assertEqual(spec["amount"], amt)
            self.assertEqual(spec["active_days"], act_d)
            self.assertEqual(spec["featured_days"], feat_d)
            self.assertEqual(spec["promoted"], promo)

        self.assertEqual(db_mod.compute_authoritative_payment_spec("submission", "missing")[1], "Submission not found")

        for dur, amt, days in [("1_week", 35000.0, 7), ("2_weeks", 60000.0, 14), ("1_month", 100000.0, 30)]:
            spec, err = db_mod.compute_authoritative_payment_spec("boost", "1", duration=dur)
            self.assertIsNone(err)
            self.assertEqual(spec["amount"], amt)
            self.assertEqual(spec["days"], days)

        self.assertIsNotNone(db_mod.compute_authoritative_payment_spec("boost", "1", duration="99_years")[1])

        spec, err = db_mod.compute_authoritative_payment_spec("renewal", "1", duration="1_month")
        self.assertIsNone(err)
        self.assertEqual(spec["amount"], 30000.0)
        self.assertEqual(spec["days"], 30)

        intent = db_mod.create_payment_intent("boost", "1", 35000.0, actor_id="u1", actor_email="a@b.com", metadata={"duration": "1_week"})
        fetched = db_mod.get_payment_intent(intent["tx_ref"])
        self.assertEqual(fetched["status"], "pending")
        self.assertEqual(fetched["metadata"]["duration"], "1_week")
        self.assertTrue(db_mod.mark_payment_intent_fulfilled(intent["tx_ref"]))
        self.assertFalse(db_mod.mark_payment_intent_fulfilled(intent["tx_ref"]))
        self.assertEqual(db_mod.get_payment_intent(intent["tx_ref"])["status"], "fulfilled")

    def test_approve_submission_idempotent_and_all_tiers(self):
        sub_id = self._insert_sub(plan_tier="featured_2w")
        res1 = db_mod.approve_submission(sub_id)
        self.assertTrue(res1["success"])
        self.assertFalse(res1["already_approved"])
        self.assertTrue(res1["promoted"])

        res2 = db_mod.approve_submission(sub_id)
        self.assertTrue(res2["success"])
        self.assertTrue(res2["already_approved"])
        self.assertEqual(res1["listing_id"], res2["listing_id"])

        listing = db_mod.get_listing_by_id(res1["listing_id"])
        self.assertTrue(listing["promoted"])
        fu_dt = db_mod._parse_dt_utc(listing["featuredUntil"])
        delta_days = (fu_dt - datetime.now(timezone.utc)).total_seconds() / 86400
        self.assertGreater(delta_days, 13.0)
        self.assertLess(delta_days, 14.5)

    def test_fulfill_payment_webhook_before_verify_idempotent_and_30d_renewal(self):
        # 1. Renewal grants 30 days (not 365) and is idempotent across webhook + verify
        conn = db_mod.get_connection()
        try:
            past_exp = (datetime.now(timezone.utc) - timedelta(days=5)).strftime("%Y-%m-%d")
            conn.execute("UPDATE listings SET expires_at = ? WHERE id = '1'", (past_exp,))
            conn.commit()
        finally:
            conn.close()

        intent = db_mod.create_payment_intent("renewal", "1", 30000.0, tx_ref="LU_REN_TEST1")
        res_webhook = db_mod.fulfill_payment({
            "tx_ref": intent["tx_ref"],
            "transaction_id": "9001",
            "amount": 30000,
            "payment_type": "renewal",
            "target_id": "1",
            "customer_email": "owner@example.com",
            "metadata": None,
        })
        self.assertTrue(res_webhook["success"])
        self.assertFalse(res_webhook["already_fulfilled"])

        conn = db_mod.get_connection()
        try:
            new_exp = conn.execute("SELECT expires_at FROM listings WHERE id = '1'").fetchone()["expires_at"]
        finally:
            conn.close()
        expected_min = (datetime.now(timezone.utc) + timedelta(days=29)).strftime("%Y-%m-%d")
        expected_max = (datetime.now(timezone.utc) + timedelta(days=31)).strftime("%Y-%m-%d")
        self.assertGreaterEqual(new_exp, expected_min)
        self.assertLessEqual(new_exp, expected_max)

        # Second call (e.g. /verify arriving after /webhook) must NOT add another 30 days
        res_verify = db_mod.fulfill_payment({
            "tx_ref": intent["tx_ref"],
            "transaction_id": "9001",
            "amount": 30000,
            "payment_type": "renewal",
            "target_id": "1",
            "customer_email": "owner@example.com",
            "metadata": None,
        })
        self.assertTrue(res_verify["already_fulfilled"])
        self.assertEqual(res_verify["payment_id"], res_webhook["payment_id"])
        self.assertEqual(db_mod.get_payment_intent(intent["tx_ref"])["status"], "fulfilled")

        conn = db_mod.get_connection()
        try:
            after_exp = conn.execute("SELECT expires_at FROM listings WHERE id = '1'").fetchone()["expires_at"]
        finally:
            conn.close()
        self.assertEqual(after_exp, new_exp)

        # 2. Accepted submission auto-publishes via fulfill_payment and record_payment delegates
        sub_id = self._insert_sub(plan_tier="featured_1w")
        conn = db_mod.get_connection()
        try:
            conn.execute("UPDATE submissions SET status = 'accepted' WHERE id = ?", (sub_id,))
            conn.commit()
        finally:
            conn.close()

        pay_id = db_mod.record_payment({
            "tx_ref": "LU_SUB_AUTO1",
            "transaction_id": "9002",
            "amount": 35000,
            "payment_type": "submission",
            "target_id": sub_id,
            "customer_email": "vendor@example.com",
        })
        self.assertTrue(bool(pay_id))
        conn = db_mod.get_connection()
        try:
            sub_row = conn.execute("SELECT status, payment_status, listing_id FROM submissions WHERE id = ?", (sub_id,)).fetchone()
        finally:
            conn.close()
        self.assertEqual(sub_row["status"], "approved")
        self.assertEqual(sub_row["payment_status"], "paid")
        self.assertTrue(bool(sub_row["listing_id"]))

    def test_resolve_vendor_request_guards_and_sanitization(self):
        req_bad = db_mod.create_vendor_request("1", "edit", "a@b.com", "+2348011111111", {"category": "invalid-cat"})
        ok, err = db_mod.resolve_vendor_request(req_bad, "approve")
        self.assertFalse(ok)
        self.assertIn("Invalid category", err)

        req_good = db_mod.create_vendor_request("1", "edit", "a@b.com", "+2348011111111", {
            "name": "<script>alert(1)</script>New Hotel",
            "category": "Other: Luxury Spa",
            "whatsapp": "08031234567",
            "instagram": "https://instagram.com/new_hotel/",
        })
        ok, err = db_mod.resolve_vendor_request(req_good, "approve")
        self.assertTrue(ok, err)
        listing = db_mod.get_listing_by_id("1")
        self.assertIn("&lt;script&gt;", listing["name"])
        self.assertEqual(listing["category"], "other: luxury spa")
        self.assertEqual(listing["whatsapp"], "+2348031234567")
        self.assertEqual(listing["instagram"], "new_hotel")

        # Duplicate resolution blocked
        ok2, err2 = db_mod.resolve_vendor_request(req_good, "approve")
        self.assertFalse(ok2)
        self.assertIn("already approved", err2)

    def test_fulfill_payment_failed_and_pending_then_successful_transition(self):
        # Set listing '1' expires_at to a known past date so 30d renewal extends from today
        past_exp = (datetime.now(timezone.utc) - timedelta(days=5)).strftime("%Y-%m-%d")
        conn = db_mod.get_connection()
        try:
            conn.execute("UPDATE listings SET expires_at = ? WHERE id = '1'", (past_exp,))
            conn.commit()
        finally:
            conn.close()

        intent = db_mod.create_payment_intent("renewal", "1", 30000.0, tx_ref="LU_FAIL_THEN_OK")

        # 1. Failed payment call must NOT mark fulfilled_at or payment_intents.status='fulfilled'
        res_fail = db_mod.fulfill_payment({
            "tx_ref": intent["tx_ref"],
            "transaction_id": "",
            "flw_ref": "",
            "amount": 30000,
            "status": "failed",
            "payment_type": "renewal",
            "target_id": "1",
            "customer_email": "owner@example.com",
            "metadata": None,
        })
        self.assertFalse(res_fail["success"])
        self.assertFalse(res_fail["already_fulfilled"])

        conn = db_mod.get_connection()
        try:
            pay_row = conn.execute("SELECT status, transaction_id, flw_ref, fulfilled_at FROM payments WHERE tx_ref = ?", (intent["tx_ref"],)).fetchone()
            exp_after_fail = conn.execute("SELECT expires_at FROM listings WHERE id = '1'").fetchone()["expires_at"]
        finally:
            conn.close()
        self.assertEqual(pay_row["status"], "failed")
        self.assertEqual(pay_row["fulfilled_at"], "")
        self.assertEqual(exp_after_fail, past_exp)
        self.assertEqual(db_mod.get_payment_intent(intent["tx_ref"])["status"], "pending")
        self.assertEqual(db_mod.get_payment_intent(intent["tx_ref"])["fulfilled_at"], "")

        # 2. Pending retry also must NOT fulfill
        res_pending = db_mod.fulfill_payment({
            "tx_ref": intent["tx_ref"],
            "transaction_id": "",
            "flw_ref": "",
            "amount": 30000,
            "status": "pending",
            "payment_type": "renewal",
            "target_id": "1",
            "customer_email": "owner@example.com",
        })
        self.assertFalse(res_pending["success"])
        self.assertFalse(res_pending["already_fulfilled"])
        self.assertEqual(db_mod.get_payment_intent(intent["tx_ref"])["status"], "pending")

        # 3. Successful retry transitions payment to successful, fills tx/flw refs, and fulfills once
        res_ok = db_mod.fulfill_payment({
            "tx_ref": intent["tx_ref"],
            "transaction_id": "88003",
            "flw_ref": "FLW_88003",
            "amount": 30000,
            "status": "successful",
            "payment_type": "renewal",
            "target_id": "1",
            "customer_email": "owner@example.com",
        })
        self.assertTrue(res_ok["success"])
        self.assertFalse(res_ok["already_fulfilled"])
        self.assertEqual(res_ok["payment_id"], res_fail["payment_id"])

        conn = db_mod.get_connection()
        try:
            pay_row_ok = conn.execute("SELECT status, transaction_id, flw_ref, fulfilled_at FROM payments WHERE tx_ref = ?", (intent["tx_ref"],)).fetchone()
            exp_after_ok = conn.execute("SELECT expires_at FROM listings WHERE id = '1'").fetchone()["expires_at"]
        finally:
            conn.close()
        self.assertEqual(pay_row_ok["status"], "successful")
        self.assertEqual(pay_row_ok["transaction_id"], "88003")
        self.assertEqual(pay_row_ok["flw_ref"], "FLW_88003")
        self.assertTrue(bool((pay_row_ok["fulfilled_at"] or "").strip()))
        self.assertEqual(db_mod.get_payment_intent(intent["tx_ref"])["status"], "fulfilled")
        self.assertTrue(bool((db_mod.get_payment_intent(intent["tx_ref"])["fulfilled_at"] or "").strip()))

        expected_min = (datetime.now(timezone.utc) + timedelta(days=29)).strftime("%Y-%m-%d")
        expected_max = (datetime.now(timezone.utc) + timedelta(days=31)).strftime("%Y-%m-%d")
        self.assertGreaterEqual(exp_after_ok, expected_min)
        self.assertLessEqual(exp_after_ok, expected_max)

        # 4. Third (duplicate) successful call returns already_fulfilled=True without double-extending
        res_dup = db_mod.fulfill_payment({
            "tx_ref": intent["tx_ref"],
            "transaction_id": "88003",
            "flw_ref": "FLW_88003",
            "amount": 30000,
            "status": "successful",
            "payment_type": "renewal",
            "target_id": "1",
            "customer_email": "owner@example.com",
        })
        self.assertTrue(res_dup["success"])
        self.assertTrue(res_dup["already_fulfilled"])
        conn = db_mod.get_connection()
        try:
            exp_after_dup = conn.execute("SELECT expires_at FROM listings WHERE id = '1'").fetchone()["expires_at"]
        finally:
            conn.close()
        self.assertEqual(exp_after_dup, exp_after_ok)

    def test_resolve_vendor_request_rejects_short_entity_custom_category(self):
        before_cat = db_mod.get_listing_by_id("1")["category"]

        req_entity = db_mod.create_vendor_request("1", "edit", "a@b.com", "+2348011111111", {"category": "other: &"})
        ok_bad, err_bad = db_mod.resolve_vendor_request(req_entity, "approve")
        self.assertFalse(ok_bad)
        self.assertIn("Invalid custom category", err_bad)
        self.assertEqual(db_mod.get_listing_by_id("1")["category"], before_cat)

        req_valid = db_mod.create_vendor_request("1", "edit", "a@b.com", "+2348011111111", {"category": "other: Event Planning"})
        ok_good, err_good = db_mod.resolve_vendor_request(req_valid, "approve")
        self.assertTrue(ok_good, err_good)
        self.assertEqual(db_mod.get_listing_by_id("1")["category"], "other: event planning")


class TestItems9_10_11SyncVendorAuthReviews(_TempDBTestCase):
    def test_vendor_ownership_no_name_spy_and_schema(self):
        conn = db_mod.get_connection()
        try:
            conn.execute(
                "INSERT INTO listings (id, name, category, area, description, price_range, owner_email) VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("v-own-1", "Shared Name Co", "service", "Yaba", "Owned by vendor A", "₦10,000", "a@example.com"),
            )
            conn.execute(
                "INSERT INTO listings (id, name, category, area, description, price_range, owner_email) VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("v-other-1", "Shared Name Co", "service", "Ikoyi", "Owned by vendor B", "₦50,000", "b@example.com"),
            )
            conn.commit()
        finally:
            conn.close()

        items = db_mod.get_vendor_listings("a@example.com", business_name="Shared Name Co")
        self.assertEqual([i["id"] for i in items], ["v-own-1"])
        self.assertEqual(items[0]["priceRange"], "₦10,000")
        self.assertEqual(items[0]["price_range"], "₦10,000")
        self.assertIn("photos", items[0])
        self.assertIn("image", items[0])

    def test_upsert_user_prevents_email_takeover(self):
        u = db_mod.upsert_user("uid-original", "victim@example.com", "Victim")
        self.assertEqual(u["firebase_uid"], "uid-original")
        with self.assertRaises(ValueError):
            db_mod.upsert_user("uid-attacker", "VICTIM@example.com", "Attacker")

    def test_get_recent_submission_window_and_rejected_exclusion(self):
        sub_id = db_mod.insert_submission({
            "business_name": "Window Biz",
            "rc_number": "RC 1849201",
            "category": "hotel",
            "area": "Ikoyi",
            "description": "Nice place to stay in Ikoyi.",
            "whatsapp": "+2348031234567",
            "contact_name": "Ada",
            "contact_email": "Ada@Example.com",
        })
        self.assertIsNotNone(db_mod.get_recent_submission("ada@example.com", "window biz", minutes=5))

        # Outside window -> None
        conn = db_mod.get_connection()
        try:
            old_ts = (datetime.now(timezone.utc) - timedelta(minutes=20)).strftime("%Y-%m-%d %H:%M:%S")
            conn.execute("UPDATE submissions SET created_at = ? WHERE id = ?", (old_ts, sub_id))
            conn.commit()
        finally:
            conn.close()
        self.assertIsNone(db_mod.get_recent_submission("ada@example.com", "window biz", minutes=5))

        # Within window but rejected -> None
        conn = db_mod.get_connection()
        try:
            now_ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            conn.execute("UPDATE submissions SET created_at = ?, status = 'rejected' WHERE id = ?", (now_ts, sub_id))
            conn.commit()
        finally:
            conn.close()
        self.assertIsNone(db_mod.get_recent_submission("ada@example.com", "window biz", minutes=5))

    def test_unified_reviews_for_vendor_and_user_strip_pii(self):
        vendor_id, err = db_mod.register_vendor("legacy_v@example.com", "secret123", "Legacy Kitchen", "+2348011112222", "RC 123456")
        self.assertIsNone(err)
        rev_v = db_mod.create_review(vendor_id, "1", 5, "Awesome place for executives!")
        self.assertEqual(rev_v["status"], "pending")

        pending = db_mod.get_admin_pending_reviews()
        self.assertTrue(any(r["id"] == rev_v["id"] and r["user_email"] == "legacy_v@example.com" for r in pending))

        self.assertTrue(db_mod.approve_review(rev_v["id"], "Looks good"))
        pub = db_mod.get_public_reviews("1")
        self.assertEqual(pub["count"], 1)
        self.assertEqual(pub["reviews"][0]["author_name"], "Legacy Kitchen")
        self.assertNotIn("email", pub["reviews"][0])
        self.assertNotIn("vendor_email", pub["reviews"][0])

    def test_supabase_sync_payloads_and_user_before_review(self):
        calls = []

        def fake_upsert(table, data, on_conflict="id"):
            calls.append((table, dict(data), on_conflict))
            return True

        with patch.dict(os.environ, {"LAGOS_TEST_MODE": "0"}), \
             patch.object(db_mod, "is_supabase_enabled", return_value=True), \
             patch.object(db_mod, "supabase_upsert", side_effect=fake_upsert), \
             patch.object(db_mod, "supabase_sync_review", side_effect=lambda d: calls.append(("reviews", dict(d), "id")) or True):
            u = db_mod.upsert_user("uid-sync-1", "sync@example.com", "Sync User")
            calls.clear()
            db_mod.create_review(u["id"], "1", 5, "Great service and clean rooms!")

        self.assertGreaterEqual(len(calls), 2)
        self.assertEqual(calls[0][0], "users")
        self.assertEqual(calls[1][0], "reviews")
        self.assertNotIn("author_name", calls[1][1])
        self.assertNotIn("author_email", calls[1][1])
        self.assertEqual(calls[1][1]["star_rating"], 5)

        sub_payload = db_mod._build_submission_sync_payload({"id": "s1", "business_name": "Biz", "listing_id": "ignored"})
        self.assertNotIn("listing_id", sub_payload)
        self.assertEqual(sub_payload["business_name"], "Biz")


class TestItem12ValidatorsFlutterwaveEmailRateLimiter(unittest.TestCase):
    def test_validators_hardening(self):
        base = {
            "business_name": "Ikoyi Bistro",
            "rc_number": "RC 1849201",
            "category": "other: Fine Dining & Wine",
            "area": "Ikoyi",
            "description": "Upscale contemporary restaurant in Ikoyi.",
            "whatsapp": "08031234567",
            "drive_link": "javascript:alert(1)",
            "plan_tier": "standard",
            "contact_name": "Chidi",
            "contact_email": "chidi@example.com",
        }
        ok, cleaned, err = validators.validate_submission_payload(base)
        self.assertTrue(ok, err)
        self.assertEqual(cleaned["category"], "other: fine dining &amp; wine")
        self.assertEqual(cleaned["drive_link"], "")
        self.assertEqual(cleaned["plan_tier"], "verified")

        # Invalid RC rejected
        bad_rc = dict(base, rc_number="INVALID")
        self.assertFalse(validators.validate_submission_payload(bad_rc)[0])

        # Invalid other variations rejected
        for bad_cat in ("other:", "other:   ", "other: a", "other: &", "otherworld"):
            self.assertFalse(validators.validate_submission_payload(dict(base, category=bad_cat))[0], bad_cat)

        # Non-string fields do not raise AttributeError
        non_str = dict(base, business_name=12345, category=["hotel"])
        ok_ns, _, _ = validators.validate_submission_payload(non_str)
        self.assertFalse(ok_ns)

        # Upload filename traversal stripped and returns /uploads/
        png = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
        with tempfile.TemporaryDirectory() as tmp_up, \
             patch.object(validators, "UPLOAD_DIR", tmp_up), \
             patch.dict(os.environ, {"LAGOS_TEST_MODE": "1"}):
            paths = validators.process_uploaded_photos([png], "../../etc/passwd")
            self.assertEqual(len(paths), 1)
            self.assertTrue(paths[0].startswith("/uploads/vendor_"))
            self.assertNotIn("..", paths[0])

    def test_flutterwave_strict_amount_and_urlerror_gating(self):
        for bad_amt in (None, 0, -50, float("nan"), True, "abc"):
            ok, data = flutterwave.verify_flutterwave_transaction("mock_123", expected_amount=bad_amt)
            self.assertFalse(ok, f"Should fail for expected_amount={bad_amt}")

        # Production mode (LAGOS_TEST_MODE=0) must NOT auto-approve on URLError even with FLWSECK_TEST
        with patch.dict(os.environ, {"LAGOS_TEST_MODE": "0"}), \
             patch.object(flutterwave, "FLW_SECRET_KEY", "FLWSECK_TEST-dummy"), \
             patch("urllib.request.urlopen", side_effect=urllib.error.URLError("offline")):
            ok, data = flutterwave.verify_flutterwave_transaction("12345", expected_amount=30000)
            self.assertFalse(ok)
            self.assertIn("Network error", data["error"])

        # Test mode (LAGOS_TEST_MODE=1) + FLWSECK_TEST allows fallback with exact expected_amount
        with patch.dict(os.environ, {"LAGOS_TEST_MODE": "1"}), \
             patch.object(flutterwave, "FLW_SECRET_KEY", "FLWSECK_TEST-dummy"), \
             patch("urllib.request.urlopen", side_effect=urllib.error.URLError("offline")):
            ok, data = flutterwave.verify_flutterwave_transaction("12345", expected_amount=100000)
            self.assertTrue(ok)
            self.assertEqual(data["amount"], 100000.0)

        # Null JSON data field handled safely
        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps({"status": "success", "data": None}).encode("utf-8")
        mock_resp.__enter__.return_value = mock_resp
        with patch.dict(os.environ, {"LAGOS_TEST_MODE": "0"}), \
             patch("urllib.request.urlopen", return_value=mock_resp):
            ok, data = flutterwave.verify_flutterwave_transaction("tx/123", expected_amount=30000)
            self.assertFalse(ok)

    def test_email_service_escaping_30d_copy_and_provider_guards(self):
        # XSS escaping in format_email_body and drive_link filtering
        text, html_body = email_service.format_email_body("SUB-1", {
            "business_name": "<script>alert(1)</script>Spot",
            "drive_link": "javascript:alert(2)",
            "description": "<img src=x onerror=alert(3)>",
        })
        self.assertNotIn("<script>", html_body)
        self.assertIn("&lt;script&gt;", html_body)
        self.assertNotIn("javascript:alert", html_body)

        # Acceptance email for all 4 tiers removes One-Time and resolves amount from PLAN_PRICING
        captured = []
        with patch.object(email_service, "send_email", side_effect=lambda *a, **kw: captured.append((a, kw)) or True):
            for tier, expected_amt in [("verified", "₦30,000"), ("featured_1w", "₦35,000"), ("featured_2w", "₦60,000"), ("featured", "₦100,000")]:
                captured.clear()
                email_service.send_submission_accepted_email("v@example.com", "<b>Biz</b>", "sub-1", plan_tier=tier)
                _, _, text_b, html_b = captured[0][0]
                self.assertIn(expected_amt, text_b)
                self.assertIn(expected_amt, html_b)
                self.assertIn("30-Day", text_b)
                self.assertNotIn("one-time", text_b.lower())
                self.assertNotIn("one-time", html_b.lower())
                self.assertNotIn("<b>Biz</b>", html_b)

        # Mailgun & SMTP skipped in LAGOS_TEST_MODE=1; failure in prod returns False
        with patch.dict(os.environ, {"LAGOS_TEST_MODE": "1"}), \
             patch.object(email_service, "RESEND_API_KEY", ""), \
             patch.object(email_service, "MAILGUN_API_KEY", "mg-key"), \
             patch.object(email_service, "MAILGUN_DOMAIN", "mg.example.com"), \
             patch.object(email_service, "SMTP_HOST", "smtp.example.com"), \
             patch.object(email_service, "SMTP_USER", "user"), \
             patch.object(email_service, "SMTP_PASS", "pass"), \
             patch("urllib.request.urlopen") as mock_url, \
             patch("smtplib.SMTP") as mock_smtp:
            self.assertTrue(email_service.send_email("u@example.com", "Sub", "Txt", "<p>Hi</p>"))
            self.assertFalse(mock_url.called)
            self.assertFalse(mock_smtp.called)

        with patch.dict(os.environ, {"LAGOS_TEST_MODE": "0"}), \
             patch.object(email_service, "RESEND_API_KEY", "re_fail"), \
             patch.object(email_service, "MAILGUN_API_KEY", ""), \
             patch.object(email_service, "SMTP_HOST", ""), \
             patch("urllib.request.urlopen", side_effect=RuntimeError("network down")):
            self.assertFalse(email_service.send_email("u@example.com", "Sub", "Txt", "<p>Hi</p>"))

    def test_rate_limiter_thread_safe_bounded_and_config_wired(self):
        self.assertEqual(rate_limiter.limiter.limit, config.RATE_LIMIT_SUBMISSIONS_PER_HOUR)

        rl = rate_limiter.RateLimiter(limit=5, window_seconds=60, max_keys=3)
        results = []
        lock = threading.Lock()

        def hit():
            res = rl.is_allowed("1.2.3.4")
            with lock:
                results.append(res)

        threads = [threading.Thread(target=hit) for _ in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(sum(1 for r in results if r), 5)
        self.assertEqual(sum(1 for r in results if not r), 7)

        # Bound max_keys
        for i in range(10):
            rl.is_allowed(f"10.0.0.{i}")
        self.assertLessEqual(len(rl.requests), 3)
        rl.clear()
        self.assertEqual(len(rl.requests), 0)


if __name__ == "__main__":
    unittest.main()
