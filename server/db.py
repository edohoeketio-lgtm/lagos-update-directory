"""
SQLite Data Access Layer for Lagos Updates Directory.
Clean Architecture with parameterized queries, foreign key enforcement, auto-migration,
idempotent payment/approval fulfillment, and Supabase write-through sync.
"""
import sqlite3
import json
import os
import re
import uuid
import hashlib
import secrets
import hmac
import math
import urllib.parse
from datetime import datetime, timedelta, timezone
from .config import (
    DB_PATH,
    DATA_JSON_PATH,
    get_plan_pricing,
    get_boost_pricing,
    get_renewal_pricing,
)
from .supabase_db import (
    is_supabase_enabled,
    supabase_sync_submission,
    supabase_sync_listing,
    supabase_sync_review,
    supabase_update_review_status,
    supabase_upsert,
    _supabase_request,
)
from .validators import (
    sanitize_text,
    normalize_nigerian_phone,
    clean_instagram_handle,
    VALID_CATEGORIES,
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_now_iso() -> str:
    return _utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_dt_utc(val: str) -> datetime | None:
    if not val or not isinstance(val, str):
        return None
    s = val.strip()
    if not s:
        return None
    try:
        if len(s) == 10 and s[4] == "-" and s[7] == "-":
            return datetime.strptime(s, "%Y-%m-%d").replace(hour=23, minute=59, second=59, tzinfo=timezone.utc)
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _is_dt_expired(val: str) -> bool:
    if not val or not isinstance(val, str) or not val.strip():
        return False
    dt = _parse_dt_utc(val)
    if not dt:
        return False
    return _utc_now() > dt


def _is_effective_promoted(promoted_val, featured_until_val: str) -> bool:
    if not promoted_val:
        return False
    fu = (featured_until_val or "").strip()
    if not fu:
        return True
    exp_dt = _parse_dt_utc(fu)
    if not exp_dt:
        return False
    return exp_dt > _utc_now()


_ACTIVE_UNEXPIRED_SQL = """(is_active = 1 OR is_active IS NULL)
AND (
    expires_at IS NULL OR TRIM(expires_at) = ''
    OR (CASE WHEN length(TRIM(expires_at)) = 10
             THEN date(expires_at) >= date('now')
             ELSE datetime(expires_at) > datetime('now') END)
)"""

_EFFECTIVE_PROMOTED_SQL = """CASE WHEN promoted = 1 AND (
    featured_until IS NULL OR TRIM(featured_until) = ''
    OR (CASE WHEN length(TRIM(featured_until)) = 10
             THEN date(featured_until) >= date('now')
             ELSE datetime(featured_until) > datetime('now') END)
) THEN 1 ELSE 0 END"""


def _parse_photos_field(raw_photos, fallback_image: str = "") -> tuple[list, str]:
    photos_val = []
    if raw_photos:
        if isinstance(raw_photos, list):
            photos_val = raw_photos
        else:
            try:
                parsed = json.loads(raw_photos)
                if isinstance(parsed, list):
                    photos_val = parsed
            except Exception:
                photos_val = []
    img_val = fallback_image or ""
    if not photos_val and img_val:
        photos_val = [img_val]
    if not img_val and photos_val:
        img_val = photos_val[0]
    return photos_val, img_val


def _build_listing_sync_payload(row_dict: dict) -> dict:
    photos_val, img_val = _parse_photos_field(row_dict.get("photos"), row_dict.get("image") or "")
    return {
        "id": row_dict["id"],
        "name": row_dict.get("name", ""),
        "category": row_dict.get("category", ""),
        "area": row_dict.get("area", ""),
        "description": row_dict.get("description", ""),
        "price_range": row_dict.get("price_range") or "",
        "rating": str(row_dict.get("rating") or "4.9"),
        "verified": int(row_dict.get("verified") or 0),
        "promoted": int(row_dict.get("promoted") or 0),
        "phone": row_dict.get("phone") or "",
        "whatsapp": row_dict.get("whatsapp") or "",
        "instagram": row_dict.get("instagram") or "",
        "rc_number": row_dict.get("rc_number") or "",
        "is_active": int(row_dict["is_active"]) if row_dict.get("is_active") is not None else 1,
        "owner_email": row_dict.get("owner_email") or "",
        "expires_at": row_dict.get("expires_at") or "",
        "plan_tier": row_dict.get("plan_tier") or "verified",
        "subscription_status": row_dict.get("subscription_status") or "active",
        "featured_until": row_dict.get("featured_until") or "",
        "image": img_val,
        "photos": json.dumps(photos_val),
        "views_count": int(row_dict.get("views_count") or 0),
    }


def _build_submission_sync_payload(row_dict: dict) -> dict:
    photos_raw = row_dict.get("photos", "[]")
    if isinstance(photos_raw, list):
        photos_json = json.dumps(photos_raw)
    elif isinstance(photos_raw, str):
        photos_json = photos_raw or "[]"
    else:
        photos_json = "[]"
    return {
        "id": row_dict["id"],
        "business_name": row_dict.get("business_name", ""),
        "category": row_dict.get("category", ""),
        "area": row_dict.get("area", ""),
        "description": row_dict.get("description", ""),
        "price_range": row_dict.get("price_range") or "",
        "whatsapp": row_dict.get("whatsapp", ""),
        "instagram": row_dict.get("instagram") or "",
        "drive_link": row_dict.get("drive_link") or "",
        "photos": photos_json,
        "plan_tier": row_dict.get("plan_tier") or "verified",
        "payment_status": row_dict.get("payment_status") or "unpaid",
        "payment_tx_ref": row_dict.get("payment_tx_ref") or "",
        "payment_amount": float(row_dict.get("payment_amount") or 0.0),
        "contact_name": row_dict.get("contact_name", ""),
        "contact_email": row_dict.get("contact_email", ""),
        "status": row_dict.get("status") or "pending",
        "notes": row_dict.get("notes") or "",
        "email_sent": int(row_dict.get("email_sent") or 0),
        "rc_number": row_dict.get("rc_number") or "",
        "vendor_id": row_dict.get("vendor_id") or "",
    }


def _sync_listing_safe(listing_row: dict) -> None:
    if is_supabase_enabled() and listing_row:
        try:
            supabase_sync_listing(_build_listing_sync_payload(listing_row))
        except Exception as e:
            print("[Supabase Sync Error] listing:", e)


def _sync_submission_safe(sub_row: dict) -> None:
    if is_supabase_enabled() and sub_row:
        try:
            supabase_sync_submission(_build_submission_sync_payload(sub_row))
        except Exception as e:
            print("[Supabase Sync Error] submission:", e)


def _sync_supabase_table_safe(table: str, payload: dict, on_conflict: str = "id") -> None:
    if is_supabase_enabled() and payload:
        try:
            supabase_upsert(table, payload, on_conflict=on_conflict)
        except Exception as e:
            print(f"[Supabase Sync Error] {table}:", e)


def get_connection():
    db_dir = os.path.dirname(DB_PATH)
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=25.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=25000;")
    except Exception:
        pass
    return conn


def init_db():
    """Initializes tables, migrates schemas, creates indexes, and seeds initial data from listings.json if empty."""
    conn = get_connection()
    try:
        cursor = conn.cursor()

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS listings (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            category TEXT NOT NULL,
            area TEXT NOT NULL,
            description TEXT NOT NULL,
            price_range TEXT,
            rating TEXT DEFAULT '4.9',
            verified INTEGER DEFAULT 0,
            promoted INTEGER DEFAULT 0,
            phone TEXT,
            whatsapp TEXT,
            instagram TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            rc_number TEXT DEFAULT ''
        );
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS submissions (
            id TEXT PRIMARY KEY,
            business_name TEXT NOT NULL,
            category TEXT NOT NULL,
            area TEXT NOT NULL,
            description TEXT NOT NULL,
            price_range TEXT,
            whatsapp TEXT NOT NULL,
            instagram TEXT,
            drive_link TEXT DEFAULT '',
            photos TEXT DEFAULT '[]',
            plan_tier TEXT DEFAULT 'verified',
            contact_name TEXT NOT NULL,
            contact_email TEXT NOT NULL,
            status TEXT DEFAULT 'pending',
            notes TEXT,
            email_sent INTEGER DEFAULT 0,
            rc_number TEXT DEFAULT '',
            vendor_id TEXT DEFAULT '',
            listing_id TEXT DEFAULT '',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS listing_requests (
            id TEXT PRIMARY KEY,
            listing_id TEXT NOT NULL,
            request_type TEXT NOT NULL,
            vendor_email TEXT NOT NULL,
            vendor_whatsapp TEXT,
            payload TEXT DEFAULT '{}',
            status TEXT DEFAULT 'pending',
            admin_notes TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            resolved_at TEXT
        );
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            firebase_uid TEXT UNIQUE NOT NULL,
            email TEXT NOT NULL,
            display_name TEXT,
            photo_url TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS vendor_profiles (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            business_name TEXT NOT NULL,
            cac_number TEXT NOT NULL,
            whatsapp TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(user_id) REFERENCES users(id)
        );
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS vendors (
            id TEXT PRIMARY KEY,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            salt TEXT NOT NULL,
            business_name TEXT,
            whatsapp TEXT,
            rc_number TEXT DEFAULT '',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY,
            vendor_id TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS review_subscribers (
            id TEXT PRIMARY KEY,
            listing_id TEXT NOT NULL,
            phone TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS reviews (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            listing_id TEXT NOT NULL,
            star_rating INTEGER NOT NULL,
            comment TEXT NOT NULL,
            status TEXT DEFAULT 'pending',
            admin_notes TEXT DEFAULT '',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            resolved_at TEXT,
            FOREIGN KEY(user_id) REFERENCES users(id),
            FOREIGN KEY(listing_id) REFERENCES listings(id)
        );
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS payments (
            id TEXT PRIMARY KEY,
            tx_ref TEXT UNIQUE NOT NULL,
            flw_ref TEXT,
            transaction_id TEXT,
            amount REAL NOT NULL,
            currency TEXT DEFAULT 'NGN',
            status TEXT DEFAULT 'successful',
            payment_type TEXT NOT NULL,
            target_id TEXT NOT NULL,
            customer_email TEXT NOT NULL,
            customer_name TEXT,
            customer_phone TEXT,
            metadata TEXT DEFAULT '{}',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            verified_at TEXT DEFAULT CURRENT_TIMESTAMP,
            fulfilled_at TEXT DEFAULT ''
        );
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS payment_intents (
            tx_ref TEXT PRIMARY KEY,
            payment_type TEXT NOT NULL,
            target_id TEXT NOT NULL,
            actor_id TEXT DEFAULT '',
            actor_email TEXT DEFAULT '',
            expected_amount REAL NOT NULL,
            metadata TEXT DEFAULT '{}',
            status TEXT DEFAULT 'pending',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            fulfilled_at TEXT DEFAULT ''
        );
        """)

        # Safe column migrations for existing databases
        migrations = [
            "ALTER TABLE listings ADD COLUMN is_active INTEGER DEFAULT 1;",
            "ALTER TABLE listings ADD COLUMN owner_email TEXT DEFAULT '';",
            "ALTER TABLE listings ADD COLUMN expires_at TEXT DEFAULT '';",
            "ALTER TABLE listings ADD COLUMN plan_tier TEXT DEFAULT 'verified';",
            "ALTER TABLE listings ADD COLUMN subscription_status TEXT DEFAULT 'active';",
            "ALTER TABLE listings ADD COLUMN featured_until TEXT DEFAULT '';",
            "ALTER TABLE listings ADD COLUMN image TEXT DEFAULT '';",
            "ALTER TABLE listings ADD COLUMN photos TEXT DEFAULT '[]';",
            "ALTER TABLE listings ADD COLUMN views_count INTEGER DEFAULT 0;",
            "ALTER TABLE listings ADD COLUMN rc_number TEXT DEFAULT '';",
            "ALTER TABLE submissions ADD COLUMN photos TEXT DEFAULT '[]';",
            "ALTER TABLE submissions ADD COLUMN drive_link TEXT DEFAULT '';",
            "ALTER TABLE submissions ADD COLUMN payment_status TEXT DEFAULT 'unpaid';",
            "ALTER TABLE submissions ADD COLUMN payment_tx_ref TEXT DEFAULT '';",
            "ALTER TABLE submissions ADD COLUMN payment_amount REAL DEFAULT 0.0;",
            "ALTER TABLE submissions ADD COLUMN rc_number TEXT DEFAULT '';",
            "ALTER TABLE submissions ADD COLUMN vendor_id TEXT DEFAULT '';",
            "ALTER TABLE submissions ADD COLUMN listing_id TEXT DEFAULT '';",
            "ALTER TABLE listing_requests ADD COLUMN payment_status TEXT DEFAULT 'unpaid';",
            "ALTER TABLE listing_requests ADD COLUMN payment_tx_ref TEXT DEFAULT '';",
            "ALTER TABLE vendors ADD COLUMN rc_number TEXT DEFAULT '';",
            "ALTER TABLE payments ADD COLUMN fulfilled_at TEXT DEFAULT '';",
        ]
        for alter_sql in migrations:
            try:
                cursor.execute(alter_sql)
            except sqlite3.OperationalError:
                pass

        # Indexes created strictly AFTER all migrations
        index_statements = [
            "CREATE INDEX IF NOT EXISTS idx_listings_active_cat_area_promo ON listings(is_active, category, area, promoted);",
            "CREATE INDEX IF NOT EXISTS idx_listings_owner_email ON listings(owner_email);",
            "CREATE INDEX IF NOT EXISTS idx_listings_owner_email_lower ON listings(LOWER(owner_email));",
            "CREATE INDEX IF NOT EXISTS idx_submissions_email_status_created ON submissions(contact_email, status, created_at);",
            "CREATE INDEX IF NOT EXISTS idx_reviews_listing_status ON reviews(listing_id, status);",
            "CREATE INDEX IF NOT EXISTS idx_payments_tx_ref_target ON payments(tx_ref, target_id);",
            "CREATE INDEX IF NOT EXISTS idx_payments_transaction_id ON payments(transaction_id);",
            "CREATE INDEX IF NOT EXISTS idx_listing_requests_listing_status ON listing_requests(listing_id, status);",
            "CREATE INDEX IF NOT EXISTS idx_sessions_vendor_id ON sessions(vendor_id);",
            "CREATE INDEX IF NOT EXISTS idx_payment_intents_target_type ON payment_intents(payment_type, target_id, status);",
        ]
        for idx_sql in index_statements:
            cursor.execute(idx_sql)

        # Check if listings table is empty
        cursor.execute("SELECT COUNT(*) AS cnt FROM listings;")
        count = cursor.fetchone()["cnt"]

        allow_demo_seed = (
            os.environ.get("LAGOS_TEST_MODE") == "1"
            or os.environ.get("AUTO_SEED_DEMO_LISTINGS") == "1"
        )
        if count == 0 and allow_demo_seed and os.path.exists(DATA_JSON_PATH):
            try:
                with open(DATA_JSON_PATH, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    for item in data:
                        item_photos = item.get("photos", [])
                        if not item_photos and item.get("image"):
                            item_photos = [item.get("image")]
                        photos_json = json.dumps(item_photos)
                        v_count = int(item.get("views_count", 140))
                        cursor.execute("""
                        INSERT OR IGNORE INTO listings (
                            id, name, category, area, description,
                            price_range, rating, verified, promoted,
                            phone, whatsapp, instagram, image, photos, views_count
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """, (
                            item.get("id"),
                            item.get("name"),
                            item.get("category"),
                            item.get("area"),
                            item.get("description"),
                            item.get("priceRange"),
                            item.get("rating", "4.9"),
                            1 if item.get("verified") else 0,
                            1 if item.get("promoted") else 0,
                            item.get("phone", ""),
                            item.get("whatsapp", ""),
                            item.get("instagram", ""),
                            item.get("image", ""),
                            photos_json,
                            v_count,
                        ))
                conn.commit()
                print(f"Auto-seeded {len(data)} listings from listings.json into SQLite.")
            except Exception as e:
                print("Notice: could not auto-seed listings.json:", e)

        conn.commit()
    finally:
        conn.close()


def query_listings(category=None, area=None, query=None, verified_only=False, featured_only=False):
    """Fetch active, non-expired listings with effective promoted sorting."""
    conn = get_connection()
    try:
        cursor = conn.cursor()

        sql = f"""
        SELECT *, ({_EFFECTIVE_PROMOTED_SQL}) AS effective_promoted
        FROM listings
        WHERE {_ACTIVE_UNEXPIRED_SQL}
        """
        params = []

        if category and category != "all":
            sql += " AND category = ?"
            params.append(category)

        if area and area != "all":
            sql += " AND LOWER(area) LIKE ?"
            params.append(f"%{area.lower()}%")

        if verified_only:
            sql += " AND verified = 1"

        if featured_only:
            sql += f" AND ({_EFFECTIVE_PROMOTED_SQL}) = 1"

        if query:
            q = f"%{query.lower()}%"
            sql += " AND (LOWER(name) LIKE ? OR LOWER(area) LIKE ? OR LOWER(description) LIKE ?)"
            params.extend([q, q, q])

        sql += " ORDER BY effective_promoted DESC, name ASC"

        cursor.execute(sql, params)
        rows = cursor.fetchall()
    finally:
        conn.close()

    result = []
    for r in rows:
        photos_val, img_val = _parse_photos_field(
            r["photos"] if "photos" in r.keys() else None,
            r["image"] if "image" in r.keys() else "",
        )
        v_count = int(r["views_count"]) if ("views_count" in r.keys() and r["views_count"] is not None) else 0
        eff_promo = bool(r["effective_promoted"])

        result.append({
            "id": r["id"],
            "name": r["name"],
            "category": r["category"],
            "area": r["area"],
            "description": r["description"],
            "priceRange": r["price_range"],
            "rating": r["rating"],
            "verified": bool(r["verified"]),
            "promoted": eff_promo,
            "phone": r["phone"],
            "whatsapp": r["whatsapp"],
            "instagram": r["instagram"],
            "image": img_val,
            "photos": photos_val,
            "views_count": v_count,
        })
    return result


def get_listing_by_id(listing_id: str):
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            f"""
            SELECT *, ({_EFFECTIVE_PROMOTED_SQL}) AS effective_promoted
            FROM listings
            WHERE id = ? AND {_ACTIVE_UNEXPIRED_SQL}
            """,
            (listing_id,),
        )
        row = cursor.fetchone()
    finally:
        conn.close()

    if not row:
        return None

    photos_val, img_val = _parse_photos_field(
        row["photos"] if "photos" in row.keys() else None,
        row["image"] if "image" in row.keys() else "",
    )
    v_count = int(row["views_count"]) if ("views_count" in row.keys() and row["views_count"] is not None) else 0
    eff_promo = bool(row["effective_promoted"])
    fu_val = (row["featured_until"] or "") if "featured_until" in row.keys() else ""

    return {
        "id": row["id"],
        "name": row["name"],
        "category": row["category"],
        "area": row["area"],
        "description": row["description"],
        "priceRange": row["price_range"],
        "rating": row["rating"],
        "verified": bool(row["verified"]),
        "promoted": eff_promo,
        "featured": eff_promo,
        "featuredUntil": fu_val if eff_promo else "",
        "phone": row["phone"],
        "whatsapp": row["whatsapp"],
        "instagram": row["instagram"],
        "image": img_val,
        "photos": photos_val,
        "views_count": v_count,
    }


def increment_listing_views(listing_id: str) -> int:
    """Atomically increments the view count for a listing and returns the new count."""
    conn = get_connection()
    new_views = 0
    try:
        cursor = conn.cursor()
        cursor.execute("UPDATE listings SET views_count = COALESCE(views_count, 0) + 1 WHERE id = ?", (listing_id,))
        conn.commit()
        cursor.execute("SELECT views_count FROM listings WHERE id = ?", (listing_id,))
        row = cursor.fetchone()
        if row and row["views_count"] is not None:
            new_views = int(row["views_count"])
    finally:
        conn.close()

    if is_supabase_enabled() and new_views > 0:
        try:
            safe_id = urllib.parse.quote(str(listing_id), safe="")
            _supabase_request("listings", method="PATCH", params=f"id=eq.{safe_id}", body={"views_count": new_views})
        except Exception as e:
            print("[Supabase Sync Error] listing views:", e)

    return new_views


def insert_submission(cleaned_data: dict, saved_photos: list = None, vendor_id: str = "") -> str:
    """Inserts a new business application into SQLite with photos, CAC RC number, and vendor ID."""
    conn = get_connection()
    submission_id = str(uuid.uuid4())
    photos_list = saved_photos or []
    photos_json = json.dumps(photos_list)
    rc_number = str(cleaned_data.get("rc_number", "")).strip().upper()
    sub_row = None

    try:
        cursor = conn.cursor()
        cursor.execute("""
        INSERT INTO submissions (
            id, business_name, category, area, description,
            price_range, whatsapp, instagram, drive_link, photos,
            plan_tier, contact_name, contact_email, status, rc_number, vendor_id, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, CURRENT_TIMESTAMP)
        """, (
            submission_id,
            cleaned_data["business_name"],
            cleaned_data["category"],
            cleaned_data["area"],
            cleaned_data["description"],
            cleaned_data.get("price_range", "Price on request"),
            cleaned_data["whatsapp"],
            cleaned_data.get("instagram", ""),
            cleaned_data.get("drive_link", ""),
            photos_json,
            cleaned_data.get("plan_tier", "verified"),
            cleaned_data["contact_name"],
            cleaned_data["contact_email"],
            rc_number,
            vendor_id or "",
        ))
        conn.commit()
        cursor.execute("SELECT * FROM submissions WHERE id = ?", (submission_id,))
        fetched = cursor.fetchone()
        if fetched:
            sub_row = dict(fetched)
    finally:
        conn.close()

    _sync_submission_safe(sub_row)
    return submission_id


def mark_submission_email_sent(submission_id: str):
    conn = get_connection()
    sub_row = None
    try:
        cursor = conn.cursor()
        cursor.execute("UPDATE submissions SET email_sent = 1 WHERE id = ?", (submission_id,))
        conn.commit()
        cursor.execute("SELECT * FROM submissions WHERE id = ?", (submission_id,))
        fetched = cursor.fetchone()
        if fetched:
            sub_row = dict(fetched)
    finally:
        conn.close()

    _sync_submission_safe(sub_row)


def slugify(text: str) -> str:
    s = (text or "").lower().strip()
    s = re.sub(r"[^\w\s-]", "", s)
    s = re.sub(r"[\s_-]+", "-", s)
    return s.strip("-")


def _approve_submission_with_cursor(cursor, submission_id: str, make_featured: bool = False) -> tuple[dict | None, dict | None, dict | None]:
    """
    Core idempotent submission approval operating on an existing transaction cursor.
    Returns: (result_dict, listing_row_for_sync, submission_row_for_sync)
    """
    cursor.execute("SELECT * FROM submissions WHERE id = ?", (submission_id,))
    sub = cursor.fetchone()
    if not sub:
        return None, None, None

    owner_email = (sub["contact_email"] or "").lower().strip()
    raw_plan = (sub["plan_tier"] or "verified").strip().lower()
    norm_plan = "verified" if raw_plan == "standard" else raw_plan
    plan_spec = get_plan_pricing(norm_plan) or get_plan_pricing("verified")
    if norm_plan not in ("verified", "featured_1w", "featured_2w", "featured", "featured_1m"):
        norm_plan = "verified"

    # Idempotency check: already approved -> return existing listing without creating duplicate <slug>-2
    if sub["status"] == "approved":
        existing_lid = (sub["listing_id"] or "").strip() if "listing_id" in sub.keys() else ""
        existing_listing = None
        if existing_lid:
            cursor.execute("SELECT * FROM listings WHERE id = ?", (existing_lid,))
            existing_listing = cursor.fetchone()
        if not existing_listing:
            cursor.execute(
                "SELECT * FROM listings WHERE LOWER(owner_email) = LOWER(?) AND LOWER(name) = LOWER(?) ORDER BY created_at DESC LIMIT 1",
                (owner_email, sub["business_name"]),
            )
            existing_listing = cursor.fetchone()
        if not existing_listing:
            base_slug = slugify(sub["business_name"]) or "listing"
            cursor.execute("SELECT * FROM listings WHERE id = ?", (base_slug,))
            existing_listing = cursor.fetchone()
        if existing_listing:
            existing_lid = existing_listing["id"]
            if "listing_id" in sub.keys() and (sub["listing_id"] or "").strip() != existing_lid:
                cursor.execute("UPDATE submissions SET listing_id = ? WHERE id = ?", (existing_lid, submission_id))
            is_promo = _is_effective_promoted(
                existing_listing["promoted"],
                existing_listing["featured_until"] if "featured_until" in existing_listing.keys() else "",
            )
        else:
            is_promo = bool(make_featured or plan_spec.get("promoted"))

        return {
            "success": True,
            "already_approved": True,
            "listing_id": existing_lid,
            "promoted": bool(is_promo),
            "business_name": sub["business_name"],
            "contact_email": owner_email,
            "plan_tier": norm_plan,
        }, None, None

    base_slug = slugify(sub["business_name"]) or "listing"
    listing_id = base_slug
    idx = 1
    while True:
        cursor.execute("SELECT id FROM listings WHERE id = ?", (listing_id,))
        if not cursor.fetchone():
            break
        idx += 1
        listing_id = f"{base_slug}-{idx}"

    utc_now = _utc_now()
    active_days = int(plan_spec.get("active_days", 30))
    expires_at = (utc_now + timedelta(days=active_days)).strftime("%Y-%m-%d")

    is_promoted = 1 if (make_featured or plan_spec.get("promoted")) else 0
    featured_days = int(plan_spec.get("featured_days", 0))
    if make_featured and featured_days <= 0:
        featured_days = 30
    featured_until = (
        (utc_now + timedelta(days=featured_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        if (is_promoted and featured_days > 0)
        else ""
    )

    rc_number = sub["rc_number"] if "rc_number" in sub.keys() else ""
    sub_photos_raw = sub["photos"] if "photos" in sub.keys() and sub["photos"] else "[]"
    sub_photos_list, main_image = _parse_photos_field(sub_photos_raw)

    cursor.execute("""
    INSERT INTO listings (
        id, name, category, area, description,
        price_range, rating, verified, promoted,
        phone, whatsapp, instagram, owner_email,
        plan_tier, expires_at, featured_until, rc_number, is_active,
        image, photos
    ) VALUES (?, ?, ?, ?, ?, ?, '4.9', 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
    """, (
        listing_id,
        sub["business_name"],
        sub["category"],
        sub["area"],
        sub["description"],
        sub["price_range"],
        is_promoted,
        sub["whatsapp"],
        sub["whatsapp"],
        sub["instagram"],
        owner_email,
        norm_plan,
        expires_at,
        featured_until,
        rc_number,
        main_image,
        json.dumps(sub_photos_list),
    ))

    cursor.execute(
        "UPDATE submissions SET status = 'approved', listing_id = ? WHERE id = ?",
        (listing_id, submission_id),
    )

    cursor.execute("SELECT * FROM listings WHERE id = ?", (listing_id,))
    listing_row = dict(cursor.fetchone())
    cursor.execute("SELECT * FROM submissions WHERE id = ?", (submission_id,))
    sub_row = dict(cursor.fetchone())

    result = {
        "success": True,
        "already_approved": False,
        "listing_id": listing_id,
        "promoted": bool(is_promoted),
        "business_name": sub["business_name"],
        "contact_email": owner_email,
        "plan_tier": norm_plan,
    }
    return result, listing_row, sub_row


def approve_submission(submission_id: str, make_featured: bool = False):
    """Idempotently approves a submission, creating an active listing with unified plan durations."""
    conn = get_connection()
    listing_row = None
    sub_row = None
    result = None
    try:
        cursor = conn.cursor()
        result, listing_row, sub_row = _approve_submission_with_cursor(cursor, submission_id, make_featured=make_featured)
        conn.commit()
    finally:
        conn.close()

    if listing_row:
        _sync_listing_safe(listing_row)
    if sub_row:
        _sync_submission_safe(sub_row)

    return result


def reject_submission(submission_id: str, reason: str = ""):
    """Marks a submission as rejected with editorial explanation."""
    conn = get_connection()
    sub_row = None
    ret = None
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM submissions WHERE id = ?", (submission_id,))
        sub = cursor.fetchone()
        cursor.execute("UPDATE submissions SET status = 'rejected', notes = ? WHERE id = ?", (reason, submission_id))
        conn.commit()
        if sub:
            cursor.execute("SELECT * FROM submissions WHERE id = ?", (submission_id,))
            fetched = cursor.fetchone()
            if fetched:
                sub_row = dict(fetched)
            ret = {
                "business_name": sub["business_name"],
                "contact_email": sub["contact_email"],
                "rc_number": sub["rc_number"] if "rc_number" in sub.keys() else "",
                "ref_id": submission_id[:8].upper(),
            }
    finally:
        conn.close()

    _sync_submission_safe(sub_row)
    return ret


def get_all_admin_listings():
    """Returns all listings for editorial administration, including paused/hidden and expired ones."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(f"SELECT *, ({_EFFECTIVE_PROMOTED_SQL}) AS effective_promoted FROM listings ORDER BY effective_promoted DESC, name ASC;")
        rows = cursor.fetchall()
    finally:
        conn.close()

    return [{
        "id": r["id"],
        "name": r["name"],
        "category": r["category"],
        "area": r["area"],
        "priceRange": r["price_range"],
        "verified": bool(r["verified"]),
        "promoted": bool(r["effective_promoted"]),
        "featured_until": r["featured_until"] if ("featured_until" in r.keys() and r["featured_until"]) else "",
        "expires_at": r["expires_at"] if ("expires_at" in r.keys() and r["expires_at"]) else "",
        "is_active": bool(r["is_active"]) if ("is_active" in r.keys() and r["is_active"] is not None) else True,
        "phone": r["phone"],
        "whatsapp": r["whatsapp"],
        "instagram": r["instagram"],
        "views_count": int(r["views_count"]) if ("views_count" in r.keys() and r["views_count"] is not None) else 0,
    } for r in rows]


def toggle_listing_active(listing_id: str):
    """Pauses/hides or unhides a listing from the public directory."""
    conn = get_connection()
    new_state = None
    listing_row = None
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT is_active FROM listings WHERE id = ?", (listing_id,))
        row = cursor.fetchone()
        if not row:
            return None
        current = row["is_active"] if row["is_active"] is not None else 1
        new_state = 0 if current == 1 else 1
        cursor.execute("UPDATE listings SET is_active = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (new_state, listing_id))
        conn.commit()
        cursor.execute("SELECT * FROM listings WHERE id = ?", (listing_id,))
        fetched = cursor.fetchone()
        if fetched:
            listing_row = dict(fetched)
    finally:
        conn.close()

    _sync_listing_safe(listing_row)
    return new_state


def toggle_listing_promoted(listing_id: str):
    """Features or unfeatures a listing, clearing expired or stale featured_until appropriately."""
    conn = get_connection()
    new_state = None
    listing_row = None
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT promoted, featured_until FROM listings WHERE id = ?", (listing_id,))
        row = cursor.fetchone()
        if not row:
            return None
        eff_current = _is_effective_promoted(row["promoted"], row["featured_until"] if "featured_until" in row.keys() else "")
        new_state = 0 if eff_current else 1
        if new_state == 0:
            cursor.execute(
                "UPDATE listings SET promoted = 0, featured_until = '', updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (listing_id,),
            )
        else:
            # If re-promoting and featured_until is expired, clear it so manual admin feature takes effect immediately
            fu_val = (row["featured_until"] or "").strip() if "featured_until" in row.keys() else ""
            if fu_val and _is_dt_expired(fu_val):
                fu_val = ""
            cursor.execute(
                "UPDATE listings SET promoted = 1, featured_until = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (fu_val, listing_id),
            )
        conn.commit()
        cursor.execute("SELECT * FROM listings WHERE id = ?", (listing_id,))
        fetched = cursor.fetchone()
        if fetched:
            listing_row = dict(fetched)
    finally:
        conn.close()

    _sync_listing_safe(listing_row)
    return new_state


def delete_listing(listing_id: str):
    """Permanently deletes a listing and its dependent reviews/subscribers from the directory."""
    conn = get_connection()
    deleted = False
    try:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM reviews WHERE listing_id = ?", (listing_id,))
        cursor.execute("DELETE FROM review_subscribers WHERE listing_id = ?", (listing_id,))
        cursor.execute("DELETE FROM listing_requests WHERE listing_id = ?", (listing_id,))
        cursor.execute("DELETE FROM listings WHERE id = ?", (listing_id,))
        deleted = cursor.rowcount > 0
        conn.commit()
    finally:
        conn.close()

    if is_supabase_enabled() and deleted:
        try:
            safe_id = urllib.parse.quote(str(listing_id), safe="")
            _supabase_request("listings", method="DELETE", params=f"id=eq.{safe_id}")
        except Exception as e:
            print("[Supabase Sync Error] delete listing:", e)

    return deleted


def get_recent_submission(email: str, business_name: str, minutes: int = 5):
    """Finds if this email submitted this non-rejected business name within the specified UTC minutes window."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        mins = max(1, int(minutes or 5))
        window_expr = f"-{mins} minutes"
        cursor.execute("""
        SELECT * FROM submissions
        WHERE LOWER(contact_email) = LOWER(?)
          AND LOWER(business_name) = LOWER(?)
          AND status != 'rejected'
          AND datetime(created_at) >= datetime('now', ?)
        ORDER BY created_at DESC LIMIT 1
        """, (str(email or "").strip(), str(business_name or "").strip(), window_expr))
        row = cursor.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


# ==========================================
# VENDOR AUTH & DASHBOARD DATA ACCESS
# ==========================================

def hash_password(password: str, salt: str = None):
    if not salt:
        salt = secrets.token_hex(16)
    hashed = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100000).hex()
    return hashed, salt


def register_vendor(email: str, password: str, business_name: str, whatsapp: str = "", rc_number: str = ""):
    """Registers a vendor with a hashed password/passcode and CAC registration number."""
    conn = get_connection()
    vendor_id = str(uuid.uuid4())
    pw_hash, salt = hash_password(password)
    clean_email = (email or "").lower().strip()
    clean_rc = str(rc_number or "").strip().upper()
    vendor_row = None
    updated_listings = []

    try:
        cursor = conn.cursor()
        try:
            cursor.execute("""
            INSERT INTO vendors (id, email, password_hash, salt, business_name, whatsapp, rc_number)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (vendor_id, clean_email, pw_hash, salt, (business_name or "").strip(), (whatsapp or "").strip(), clean_rc))
            conn.commit()
        except sqlite3.IntegrityError:
            return None, "Email is already registered. Please log in."

        # Associate any existing listings with matching owner email
        cursor.execute("""
        UPDATE listings SET owner_email = ?, rc_number = CASE WHEN (rc_number IS NULL OR rc_number = '') THEN ? ELSE rc_number END
        WHERE LOWER(owner_email) = ?
        """, (clean_email, clean_rc, clean_email))
        conn.commit()

        cursor.execute("SELECT * FROM vendors WHERE id = ?", (vendor_id,))
        fetched_v = cursor.fetchone()
        if fetched_v:
            vendor_row = dict(fetched_v)

        cursor.execute("SELECT * FROM listings WHERE LOWER(owner_email) = ?", (clean_email,))
        updated_listings = [dict(r) for r in cursor.fetchall()]
    finally:
        conn.close()

    _sync_supabase_table_safe("vendors", vendor_row, on_conflict="id")
    for lr in updated_listings:
        _sync_listing_safe(lr)

    return vendor_id, None


def authenticate_vendor(email: str, password: str):
    """Verifies email and password/passcode, generates 30-day session token."""
    conn = get_connection()
    session_row = None
    vendor_payload = None
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM vendors WHERE LOWER(email) = ?", ((email or "").lower().strip(),))
        vendor = cursor.fetchone()

        if not vendor:
            # Constant-time dummy PBKDF2 hash to prevent timing-based email enumeration
            hash_password((password or "")[:128], "00000000000000000000000000000000")
            return None, "Invalid email or password."

        calc_hash, _ = hash_password((password or "")[:128], vendor["salt"])
        if not hmac.compare_digest(calc_hash, vendor["password_hash"]):
            return None, "Invalid email or password."

        token = secrets.token_urlsafe(32)
        expires_at = (_utc_now() + timedelta(days=30)).isoformat()

        cursor.execute("""
        INSERT INTO sessions (token, vendor_id, expires_at)
        VALUES (?, ?, ?)
        """, (token, vendor["id"], expires_at))
        conn.commit()

        session_row = {"token": token, "vendor_id": vendor["id"], "expires_at": expires_at}
        vendor_payload = {
            "token": token,
            "vendor": {
                "id": vendor["id"],
                "email": vendor["email"],
                "business_name": vendor["business_name"],
                "whatsapp": vendor["whatsapp"],
                "rc_number": vendor["rc_number"] if "rc_number" in vendor.keys() else "",
            },
        }
    finally:
        conn.close()

    _sync_supabase_table_safe("sessions", session_row, on_conflict="token")
    return vendor_payload, None


def get_vendor_by_session(token: str):
    """Retrieves authenticated vendor by valid session token (supports legacy vendor or unified user profile)."""
    if not token:
        return None
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
        SELECT v.*, s.expires_at FROM sessions s
        JOIN vendors v ON s.vendor_id = v.id
        WHERE s.token = ?
        """, (token,))
        row = cursor.fetchone()

        if not row:
            cursor.execute("""
            SELECT u.id as user_id, u.email, vp.business_name, vp.whatsapp, vp.cac_number, s.expires_at
            FROM sessions s
            JOIN users u ON s.vendor_id = u.id
            LEFT JOIN vendor_profiles vp ON vp.user_id = u.id
            WHERE s.token = ?
            """, (token,))
            row = cursor.fetchone()
            if not row:
                return None
            if _is_dt_expired(row["expires_at"]):
                return None

            return {
                "id": row["user_id"],
                "user_id": row["user_id"],
                "email": row["email"],
                "business_name": row["business_name"] or "",
                "whatsapp": row["whatsapp"] or "",
                "rc_number": row["cac_number"] or "",
                "cac_number": row["cac_number"] or "",
            }

        if _is_dt_expired(row["expires_at"]):
            return None

        return {
            "id": row["id"],
            "email": row["email"],
            "business_name": row["business_name"],
            "whatsapp": row["whatsapp"],
            "rc_number": row["rc_number"] if "rc_number" in row.keys() else "",
        }
    finally:
        conn.close()


def upsert_user(firebase_uid: str, email: str, display_name: str = "", photo_url: str = "") -> dict:
    """
    Inserts or updates a user from Firebase/Supabase Auth credentials.
    Prevents overwriting an existing user's non-empty conflicting firebase_uid via email match.
    """
    uid_clean = str(firebase_uid or "").strip()
    email_clean = str(email or "").strip()
    if not uid_clean or not email_clean:
        raise ValueError("firebase_uid and email are required.")

    conn = get_connection()
    res = None
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM users WHERE firebase_uid = ?", (uid_clean,))
        row = cursor.fetchone()
        if row:
            user_id = row["id"]
            cursor.execute("""
                UPDATE users
                SET email = ?, display_name = ?, photo_url = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
            """, (email_clean, display_name or row["display_name"], photo_url or row["photo_url"], user_id))
        else:
            cursor.execute("SELECT * FROM users WHERE LOWER(email) = LOWER(?)", (email_clean,))
            row = cursor.fetchone()
            if row:
                existing_uid = (row["firebase_uid"] or "").strip()
                if existing_uid and existing_uid != uid_clean:
                    raise ValueError("Email already linked to a different authentication identity.")
                user_id = row["id"]
                cursor.execute("""
                    UPDATE users
                    SET firebase_uid = ?, display_name = ?, photo_url = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                """, (uid_clean, display_name or row["display_name"], photo_url or row["photo_url"], user_id))
            else:
                user_id = str(uuid.uuid4())
                cursor.execute("""
                    INSERT INTO users (id, firebase_uid, email, display_name, photo_url)
                    VALUES (?, ?, ?, ?, ?)
                """, (user_id, uid_clean, email_clean, display_name or "", photo_url or ""))
        conn.commit()

        cursor.execute("SELECT * FROM users WHERE id = ?", (user_id,))
        res = dict(cursor.fetchone())
    finally:
        conn.close()

    _sync_supabase_table_safe("users", {
        "id": res["id"],
        "firebase_uid": res["firebase_uid"],
        "email": res["email"],
        "display_name": res.get("display_name") or "",
        "photo_url": res.get("photo_url") or "",
    }, on_conflict="id")
    return res


def get_user_by_id(user_id: str) -> dict | None:
    """Retrieves user by primary ID."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM users WHERE id = ?", (user_id,))
        row = cursor.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_user_by_firebase_uid(firebase_uid: str) -> dict | None:
    """Retrieves user by Firebase UID."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM users WHERE firebase_uid = ?", (firebase_uid,))
        row = cursor.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_user_by_session(token: str) -> dict | None:
    """Retrieves authenticated user by valid session token."""
    if not token:
        return None
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
        SELECT u.*, s.expires_at FROM sessions s
        JOIN users u ON s.vendor_id = u.id
        WHERE s.token = ?
        """, (token,))
        row = cursor.fetchone()
        if not row:
            return None
        if _is_dt_expired(row["expires_at"]):
            return None
        return dict(row)
    finally:
        conn.close()


def get_vendor_profile_by_user_id(user_id: str) -> dict | None:
    """Retrieves progressive vendor profile for a user."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM vendor_profiles WHERE user_id = ?", (user_id,))
        row = cursor.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def save_vendor_profile(user_id: str, business_name: str, cac_number: str, whatsapp: str) -> dict:
    """Creates or updates a progressive vendor profile for an authenticated user."""
    conn = get_connection()
    res = None
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM vendor_profiles WHERE user_id = ?", (user_id,))
        row = cursor.fetchone()
        if row:
            profile_id = row["id"]
            cursor.execute("""
                UPDATE vendor_profiles
                SET business_name = ?, cac_number = ?, whatsapp = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
            """, (business_name, cac_number, whatsapp, profile_id))
        else:
            profile_id = str(uuid.uuid4())
            cursor.execute("""
                INSERT INTO vendor_profiles (id, user_id, business_name, cac_number, whatsapp)
                VALUES (?, ?, ?, ?, ?)
            """, (profile_id, user_id, business_name, cac_number, whatsapp))
        conn.commit()
        cursor.execute("SELECT * FROM vendor_profiles WHERE id = ?", (profile_id,))
        res = dict(cursor.fetchone())
    finally:
        conn.close()

    _sync_supabase_table_safe("vendor_profiles", {
        "id": res["id"],
        "user_id": res["user_id"],
        "business_name": res["business_name"],
        "cac_number": res["cac_number"],
        "whatsapp": res["whatsapp"],
    }, on_conflict="id")
    return res


def create_user_session(user_id: str) -> str:
    """Creates a 30-day session token for an authenticated user."""
    token = secrets.token_hex(32)
    expires_at = (_utc_now() + timedelta(days=30)).isoformat()
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
        INSERT INTO sessions (token, vendor_id, expires_at)
        VALUES (?, ?, ?)
        """, (token, user_id, expires_at))
        conn.commit()
    finally:
        conn.close()

    _sync_supabase_table_safe("sessions", {
        "token": token,
        "vendor_id": user_id,
        "expires_at": expires_at,
    }, on_conflict="token")
    return token


def get_vendor_listings(email: str, business_name: str = ""):
    """Gets listings owned strictly by vendor email, plus pending requests (batched)."""
    clean_email = (email or "").lower().strip() if isinstance(email, str) else ""
    if not clean_email:
        return []

    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
        SELECT * FROM listings
        WHERE LOWER(owner_email) = ?
        ORDER BY created_at DESC
        """, (clean_email,))
        rows = cursor.fetchall()

        pending_by_lid = {}
        if rows:
            listing_ids = [r["id"] for r in rows]
            placeholders = ",".join(["?"] * len(listing_ids))
            cursor.execute(
                f"""
                SELECT * FROM listing_requests
                WHERE listing_id IN ({placeholders}) AND status = 'pending'
                ORDER BY created_at DESC
                """,
                listing_ids,
            )
            for req in cursor.fetchall():
                lid = req["listing_id"]
                if lid not in pending_by_lid:
                    try:
                        parsed_payload = json.loads(req["payload"]) if req["payload"] else {}
                    except Exception:
                        parsed_payload = {}
                    pending_by_lid[lid] = {
                        "id": req["id"],
                        "type": req["request_type"],
                        "payload": parsed_payload,
                        "created_at": req["created_at"],
                    }
    finally:
        conn.close()

    utc_now = _utc_now()
    result = []
    for r in rows:
        lid = r["id"]
        featured_until_val = r["featured_until"] if "featured_until" in r.keys() and r["featured_until"] else ""
        eff_promoted = _is_effective_promoted(r["promoted"], featured_until_val)
        days_left = 0
        if eff_promoted and featured_until_val.strip():
            exp_dt = _parse_dt_utc(featured_until_val)
            if exp_dt and exp_dt > utc_now:
                days_left = max(0, math.ceil((exp_dt - utc_now).total_seconds() / 86400))

        photos_val, img_val = _parse_photos_field(
            r["photos"] if "photos" in r.keys() else None,
            r["image"] if "image" in r.keys() else "",
        )

        result.append({
            "id": lid,
            "name": r["name"],
            "category": r["category"],
            "area": r["area"],
            "description": r["description"],
            "priceRange": r["price_range"],
            "price_range": r["price_range"],
            "rating": r["rating"],
            "verified": bool(r["verified"]),
            "promoted": eff_promoted,
            "featured_until": featured_until_val,
            "boost_days_left": days_left,
            "is_active": bool(r["is_active"]) if r["is_active"] is not None else True,
            "phone": r["phone"],
            "whatsapp": r["whatsapp"],
            "instagram": r["instagram"],
            "image": img_val,
            "photos": photos_val,
            "views_count": int(r["views_count"]) if ("views_count" in r.keys() and r["views_count"] is not None) else 0,
            "expires_at": r["expires_at"] or (utc_now + timedelta(days=30)).strftime("%Y-%m-%d"),
            "plan_tier": r["plan_tier"] or "verified",
            "subscription_status": r["subscription_status"] or "active",
            "pending_request": pending_by_lid.get(lid),
        })

    return result


def get_vendor_submissions(email: str):
    """Retrieves business applications submitted by this vendor email."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
        SELECT id, business_name, category, area, description, price_range,
               whatsapp, plan_tier, status, notes, rc_number, payment_status, payment_amount, created_at
        FROM submissions
        WHERE LOWER(contact_email) = ?
        ORDER BY created_at DESC
        """, ((email or "").lower().strip(),))
        rows = cursor.fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def create_vendor_request(listing_id: str, request_type: str, vendor_email: str, vendor_whatsapp: str, payload: dict):
    """Creates a vendor edit, delete, or renewal request awaiting admin verification."""
    conn = get_connection()
    req_id = f"req-{uuid.uuid4().hex[:8]}"
    req_row = None
    try:
        cursor = conn.cursor()
        cursor.execute("""
        INSERT INTO listing_requests (id, listing_id, request_type, vendor_email, vendor_whatsapp, payload, status)
        VALUES (?, ?, ?, ?, ?, ?, 'pending')
        """, (req_id, listing_id, request_type, vendor_email, vendor_whatsapp, json.dumps(payload or {})))
        conn.commit()
        cursor.execute("SELECT * FROM listing_requests WHERE id = ?", (req_id,))
        fetched = cursor.fetchone()
        if fetched:
            req_row = dict(fetched)
    finally:
        conn.close()

    _sync_supabase_table_safe("listing_requests", req_row, on_conflict="id")
    return req_id


def get_admin_vendor_requests():
    """Fetches all pending vendor edit, delete, and renewal requests for Lagos Updates Admin."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
        SELECT lr.*, l.name AS listing_name, l.area, l.category
        FROM listing_requests lr
        LEFT JOIN listings l ON lr.listing_id = l.id
        WHERE lr.status = 'pending'
        ORDER BY lr.created_at DESC
        """)
        rows = cursor.fetchall()
    finally:
        conn.close()

    return [{
        "id": r["id"],
        "listing_id": r["listing_id"],
        "listing_name": r["listing_name"] or "Unknown Listing",
        "area": r["area"] or "",
        "category": r["category"] or "",
        "request_type": r["request_type"],
        "vendor_email": r["vendor_email"],
        "vendor_whatsapp": r["vendor_whatsapp"],
        "payload": json.loads(r["payload"]) if r["payload"] else {},
        "created_at": r["created_at"],
        "status": r["status"],
    } for r in rows]


def _sanitize_edit_payload(payload: dict) -> tuple[dict | None, str | None]:
    """Sanitizes and validates fields from a vendor edit request payload."""
    if not isinstance(payload, dict):
        return {}, None

    cleaned = {}

    if "name" in payload and payload["name"] is not None:
        val = sanitize_text(payload["name"], max_len=100)
        if val:
            cleaned["name"] = val

    if "area" in payload and payload["area"] is not None:
        val = sanitize_text(payload["area"], max_len=80)
        if val:
            cleaned["area"] = val

    if "description" in payload and payload["description"] is not None:
        val = sanitize_text(payload["description"], max_len=800)
        if val:
            cleaned["description"] = val

    if "price_range" in payload and payload["price_range"] is not None:
        val = sanitize_text(payload["price_range"], max_len=60)
        if val:
            cleaned["price_range"] = val

    if "category" in payload and payload["category"] is not None and str(payload["category"]).strip():
        raw_cat = str(payload["category"]).strip()
        cat_lower = raw_cat.lower()
        if cat_lower in VALID_CATEGORIES:
            cleaned["category"] = cat_lower
        else:
            m = re.match(r"^other\s*:\s*(.+)$", raw_cat, re.IGNORECASE)
            if not m:
                return None, "Invalid category in edit payload"
            raw_custom = m.group(1).strip()
            if len(raw_custom) < 2:
                return None, "Invalid custom category in edit payload"
            custom_clean = sanitize_text(raw_custom, max_len=60)
            if len(custom_clean) < 2:
                return None, "Invalid custom category in edit payload"
            cleaned["category"] = f"other: {custom_clean.lower()}"

    if "phone" in payload and payload["phone"] is not None and str(payload["phone"]).strip():
        norm_p = normalize_nigerian_phone(str(payload["phone"]))
        if norm_p:
            cleaned["phone"] = norm_p

    if "whatsapp" in payload and payload["whatsapp"] is not None and str(payload["whatsapp"]).strip():
        norm_w = normalize_nigerian_phone(str(payload["whatsapp"]))
        if norm_w:
            cleaned["whatsapp"] = norm_w

    if "instagram" in payload and payload["instagram"] is not None:
        cleaned["instagram"] = clean_instagram_handle(str(payload["instagram"]))

    return cleaned, None


def resolve_vendor_request(req_id: str, action: str):
    """Admin approves or rejects vendor edit/delete/renew/boost request (idempotency-guarded)."""
    if action not in ("approve", "reject"):
        return False, "Invalid action"

    conn = get_connection()
    req_row = None
    listing_row = None
    deleted_listing_id = None
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM listing_requests WHERE id = ?", (req_id,))
        req = cursor.fetchone()
        if not req:
            return False, "Request not found"

        if req["status"] != "pending":
            return False, f"Request already {req['status']}"

        listing_id = req["listing_id"]
        req_type = req["request_type"]
        try:
            payload = json.loads(req["payload"]) if req["payload"] else {}
        except Exception:
            payload = {}

        now_iso = _utc_now_iso()
        utc_now = _utc_now()

        if action == "approve":
            if req_type == "delete":
                cursor.execute("DELETE FROM reviews WHERE listing_id = ?", (listing_id,))
                cursor.execute("DELETE FROM review_subscribers WHERE listing_id = ?", (listing_id,))
                cursor.execute("DELETE FROM listings WHERE id = ?", (listing_id,))
                if cursor.rowcount > 0:
                    deleted_listing_id = listing_id
            elif req_type == "edit":
                cleaned_edit, edit_err = _sanitize_edit_payload(payload)
                if edit_err:
                    return False, edit_err
                cursor.execute("""
                UPDATE listings SET
                    name = COALESCE(?, name),
                    category = COALESCE(?, category),
                    area = COALESCE(?, area),
                    description = COALESCE(?, description),
                    price_range = COALESCE(?, price_range),
                    phone = COALESCE(?, phone),
                    whatsapp = COALESCE(?, whatsapp),
                    instagram = COALESCE(?, instagram),
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """, (
                    cleaned_edit.get("name"),
                    cleaned_edit.get("category"),
                    cleaned_edit.get("area"),
                    cleaned_edit.get("description"),
                    cleaned_edit.get("price_range"),
                    cleaned_edit.get("phone"),
                    cleaned_edit.get("whatsapp"),
                    cleaned_edit.get("instagram"),
                    listing_id,
                ))
            elif req_type == "renew":
                renewal_days = int((get_renewal_pricing("1_month") or {}).get("days", 30))
                cursor.execute("SELECT expires_at FROM listings WHERE id = ?", (listing_id,))
                l_row = cursor.fetchone()
                base_dt = utc_now
                if l_row and l_row["expires_at"]:
                    cur_exp = _parse_dt_utc(l_row["expires_at"])
                    if cur_exp and cur_exp > base_dt:
                        base_dt = cur_exp
                new_exp = (base_dt + timedelta(days=renewal_days)).strftime("%Y-%m-%d")
                cursor.execute("""
                UPDATE listings SET
                    expires_at = ?,
                    subscription_status = 'active',
                    is_active = 1,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """, (new_exp, listing_id))
            elif req_type == "boost":
                duration_key = str(payload.get("duration") or "").strip().lower()
                boost_spec = get_boost_pricing(duration_key) if duration_key else None
                if boost_spec:
                    days = int(boost_spec["days"])
                else:
                    try:
                        raw_days = int(payload.get("days", 30))
                    except (TypeError, ValueError):
                        raw_days = 30
                    days = raw_days if raw_days in (7, 14, 30) else max(1, min(raw_days, 30))

                cursor.execute("SELECT featured_until FROM listings WHERE id = ?", (listing_id,))
                l_row = cursor.fetchone()
                base_dt = utc_now
                if l_row and l_row["featured_until"]:
                    cur_fu = _parse_dt_utc(l_row["featured_until"])
                    if cur_fu and cur_fu > base_dt:
                        base_dt = cur_fu
                new_boost_until = (base_dt + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
                cursor.execute("""
                UPDATE listings SET
                    promoted = 1,
                    featured_until = ?,
                    is_active = 1,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """, (new_boost_until, listing_id))

            cursor.execute(
                "UPDATE listing_requests SET status = 'approved', resolved_at = ? WHERE id = ?",
                (now_iso, req_id),
            )
            if req_type != "delete":
                cursor.execute("SELECT * FROM listings WHERE id = ?", (listing_id,))
                fetched_l = cursor.fetchone()
                if fetched_l:
                    listing_row = dict(fetched_l)
        else:
            cursor.execute(
                "UPDATE listing_requests SET status = 'rejected', resolved_at = ? WHERE id = ?",
                (now_iso, req_id),
            )

        cursor.execute("SELECT * FROM listing_requests WHERE id = ?", (req_id,))
        fetched_req = cursor.fetchone()
        if fetched_req:
            req_row = dict(fetched_req)

        conn.commit()
    finally:
        conn.close()

    _sync_supabase_table_safe("listing_requests", req_row, on_conflict="id")
    if deleted_listing_id and is_supabase_enabled():
        try:
            safe_id = urllib.parse.quote(str(deleted_listing_id), safe="")
            _supabase_request("listings", method="DELETE", params=f"id=eq.{safe_id}")
        except Exception as e:
            print("[Supabase Sync Error] delete listing via request:", e)
    elif listing_row:
        _sync_listing_safe(listing_row)

    return True, None


def apply_listing_boost(listing_id: str, days: int):
    """Directly sets or extends a featured boost for a listing (7, 14, or 30 days)."""
    conn = get_connection()
    new_boost_until = ""
    listing_row = None
    try:
        cursor = conn.cursor()
        safe_days = max(1, int(days or 30))
        utc_now = _utc_now()
        cursor.execute("SELECT featured_until FROM listings WHERE id = ?", (listing_id,))
        row = cursor.fetchone()
        base_dt = utc_now
        if row and row["featured_until"]:
            cur_fu = _parse_dt_utc(row["featured_until"])
            if cur_fu and cur_fu > base_dt:
                base_dt = cur_fu
        new_boost_until = (base_dt + timedelta(days=safe_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        cursor.execute("""
        UPDATE listings SET
            promoted = 1,
            featured_until = ?,
            is_active = 1,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """, (new_boost_until, listing_id))
        conn.commit()
        cursor.execute("SELECT * FROM listings WHERE id = ?", (listing_id,))
        fetched = cursor.fetchone()
        if fetched:
            listing_row = dict(fetched)
    finally:
        conn.close()

    _sync_listing_safe(listing_row)
    return new_boost_until


def save_review_subscriber(listing_id: str, phone: str):
    """Saves user phone notification request for when verified reviews launch."""
    conn = get_connection()
    sub_id = str(uuid.uuid4())
    clean_phone = (phone or "").strip()
    try:
        cursor = conn.cursor()
        cursor.execute("""
        INSERT INTO review_subscribers (id, listing_id, phone)
        VALUES (?, ?, ?)
        """, (sub_id, listing_id, clean_phone))
        conn.commit()
    finally:
        conn.close()

    _sync_supabase_table_safe("review_subscribers", {
        "id": sub_id,
        "listing_id": listing_id,
        "phone": clean_phone,
    }, on_conflict="id")
    return sub_id


# ==========================================
# PAYMENT INTENTS & IDEMPOTENT FULFILLMENT
# ==========================================

def compute_authoritative_payment_spec(
    payment_type: str,
    target_id: str = "",
    duration: str = None,
    metadata: dict = None,
) -> tuple[dict | None, str | None]:
    """
    Computes authoritative payment specification (amount, duration, metadata) from DB + config pricing.
    Returns (spec_dict, error_message).
    """
    ptype = str(payment_type or "").strip().lower()
    tid = str(target_id or "").strip()
    meta = dict(metadata) if isinstance(metadata, dict) else {}

    conn = get_connection()
    try:
        cursor = conn.cursor()
        if ptype == "submission":
            if not tid:
                return None, "Submission ID is required"
            cursor.execute("SELECT id, plan_tier, payment_status, status FROM submissions WHERE id = ?", (tid,))
            sub = cursor.fetchone()
            if not sub:
                return None, "Submission not found"
            raw_plan = str(sub["plan_tier"] or "verified").strip().lower()
            norm_plan = "verified" if raw_plan == "standard" else raw_plan
            plan_spec = get_plan_pricing(norm_plan) or get_plan_pricing("verified")
            if norm_plan not in ("verified", "featured_1w", "featured_2w", "featured", "featured_1m"):
                norm_plan = "verified"
            meta_out = dict(meta)
            meta_out["plan_tier"] = norm_plan
            return {
                "payment_type": "submission",
                "target_id": tid,
                "amount": float(plan_spec["amount"]),
                "currency": "NGN",
                "plan_tier": norm_plan,
                "active_days": int(plan_spec["active_days"]),
                "featured_days": int(plan_spec["featured_days"]),
                "promoted": bool(plan_spec["promoted"]),
                "label": plan_spec["label"],
                "metadata": meta_out,
            }, None

        if ptype == "boost":
            if not tid:
                return None, "Listing ID is required"
            cursor.execute("SELECT id, owner_email FROM listings WHERE id = ?", (tid,))
            listing = cursor.fetchone()
            if not listing:
                return None, "Listing not found"
            duration_key = str(duration or meta.get("duration") or "1_month").strip().lower()
            boost_spec = get_boost_pricing(duration_key)
            if not boost_spec:
                return None, "Invalid boost duration"
            meta_out = dict(meta)
            meta_out["duration"] = duration_key
            meta_out["days"] = int(boost_spec["days"])
            return {
                "payment_type": "boost",
                "target_id": tid,
                "amount": float(boost_spec["amount"]),
                "currency": "NGN",
                "duration": duration_key,
                "days": int(boost_spec["days"]),
                "label": boost_spec["label"],
                "metadata": meta_out,
            }, None

        if ptype == "renewal":
            if not tid:
                return None, "Listing ID is required"
            cursor.execute("SELECT id, owner_email FROM listings WHERE id = ?", (tid,))
            listing = cursor.fetchone()
            if not listing:
                return None, "Listing not found"
            period_key = str(duration or meta.get("duration") or "1_month").strip().lower()
            renewal_spec = get_renewal_pricing(period_key)
            if not renewal_spec:
                return None, "Invalid renewal period"
            meta_out = dict(meta)
            meta_out["duration"] = "1_month" if period_key == "renewal" else period_key
            meta_out["days"] = int(renewal_spec["days"])
            return {
                "payment_type": "renewal",
                "target_id": tid,
                "amount": float(renewal_spec["amount"]),
                "currency": "NGN",
                "duration": meta_out["duration"],
                "days": int(renewal_spec["days"]),
                "label": renewal_spec["label"],
                "metadata": meta_out,
            }, None

        return None, "Invalid payment_type"
    finally:
        conn.close()


def create_payment_intent(
    payment_type: str,
    target_id: str,
    expected_amount: float,
    actor_id: str = "",
    actor_email: str = "",
    metadata: dict = None,
    tx_ref: str = None,
) -> dict:
    """Persists an authoritative server-side payment intent for verification/webhook matching."""
    ptype = str(payment_type or "").strip().lower()
    tid = str(target_id or "").strip()
    ref = str(tx_ref or f"LU_{ptype.upper()[:3]}_{uuid.uuid4().hex[:12]}").strip()
    meta_dict = metadata if isinstance(metadata, dict) else {}
    created_at = _utc_now_iso()
    exp_amt = float(expected_amount)

    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
        INSERT INTO payment_intents (
            tx_ref, payment_type, target_id, actor_id, actor_email,
            expected_amount, metadata, status, created_at, fulfilled_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, '')
        """, (
            ref,
            ptype,
            tid,
            str(actor_id or ""),
            str(actor_email or ""),
            exp_amt,
            json.dumps(meta_dict),
            created_at,
        ))
        conn.commit()
    finally:
        conn.close()

    return {
        "tx_ref": ref,
        "payment_type": ptype,
        "target_id": tid,
        "actor_id": str(actor_id or ""),
        "actor_email": str(actor_email or ""),
        "expected_amount": exp_amt,
        "metadata": meta_dict,
        "status": "pending",
        "created_at": created_at,
        "fulfilled_at": "",
    }


def get_payment_intent(tx_ref: str) -> dict | None:
    """Retrieves a payment intent by tx_ref with parsed JSON metadata."""
    if not tx_ref:
        return None
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM payment_intents WHERE tx_ref = ?", (str(tx_ref).strip(),))
        row = cursor.fetchone()
        if not row:
            return None
        d = dict(row)
        try:
            parsed_meta = json.loads(d.get("metadata") or "{}")
            d["metadata"] = parsed_meta if isinstance(parsed_meta, dict) else {}
        except Exception:
            d["metadata"] = {}
        return d
    finally:
        conn.close()


def mark_payment_intent_fulfilled(tx_ref: str) -> bool:
    """Marks a payment intent as fulfilled if not already fulfilled."""
    if not tx_ref:
        return False
    conn = get_connection()
    try:
        cursor = conn.cursor()
        now_iso = _utc_now_iso()
        cursor.execute("""
        UPDATE payment_intents
        SET status = 'fulfilled', fulfilled_at = ?
        WHERE tx_ref = ? AND status != 'fulfilled'
        """, (now_iso, str(tx_ref).strip()))
        changed = cursor.rowcount > 0
        conn.commit()
        return changed
    finally:
        conn.close()


def fulfill_payment(payment: dict) -> dict:
    """
    Atomically records a payment and applies its fulfillment side-effect exactly once.
    Handles metadata=None, IntegrityError on tx_ref UNIQUE, webhook-before-verify race via
    payments.fulfilled_at, 30-day unified renewals, and auto-approval of accepted submissions.
    """
    if not isinstance(payment, dict):
        raise ValueError("payment must be a dict")

    new_pay_id = str(uuid.uuid4())
    tx_ref = str(payment.get("tx_ref") or f"tx_{new_pay_id[:8]}").strip()
    flw_ref = str(payment.get("flw_ref") or "")
    transaction_id = str(payment.get("transaction_id") or "")
    amount = float(payment.get("amount") or 0.0)
    currency = str(payment.get("currency") or "NGN")
    status = str(payment.get("status") or "successful").strip().lower()
    payment_type = str(payment.get("payment_type") or "submission").strip().lower()
    target_id = str(payment.get("target_id") or "").strip()
    customer_email = str(payment.get("customer_email") or "")
    customer_name = str(payment.get("customer_name") or "")
    customer_phone = str(payment.get("customer_phone") or "")

    raw_meta = payment.get("metadata") or {}
    if isinstance(raw_meta, str):
        try:
            raw_meta = json.loads(raw_meta)
        except Exception:
            raw_meta = {}
    if not isinstance(raw_meta, dict):
        raw_meta = {}
    metadata_json = json.dumps(raw_meta)

    conn = get_connection()
    pay_row = None
    listing_row = None
    sub_row = None
    auto_approved = None
    already_fulfilled = False

    try:
        conn.execute("BEGIN IMMEDIATE;")
        cursor = conn.cursor()

        # Check existing record by tx_ref (or transaction_id)
        cursor.execute("SELECT * FROM payments WHERE tx_ref = ?", (tx_ref,))
        existing = cursor.fetchone()
        if not existing and transaction_id:
            cursor.execute("SELECT * FROM payments WHERE transaction_id = ?", (transaction_id,))
            existing = cursor.fetchone()

        if not existing:
            try:
                cursor.execute("""
                INSERT INTO payments (
                    id, tx_ref, flw_ref, transaction_id, amount, currency, status,
                    payment_type, target_id, customer_email, customer_name, customer_phone,
                    metadata, created_at, verified_at, fulfilled_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, '')
                """, (
                    new_pay_id, tx_ref, flw_ref, transaction_id, amount, currency, status,
                    payment_type, target_id, customer_email, customer_name, customer_phone,
                    metadata_json,
                ))
                cursor.execute("SELECT * FROM payments WHERE id = ?", (new_pay_id,))
                existing = cursor.fetchone()
            except sqlite3.IntegrityError:
                cursor.execute("SELECT * FROM payments WHERE tx_ref = ?", (tx_ref,))
                existing = cursor.fetchone()

        if not existing:
            raise RuntimeError("Payment record could not be created or retrieved")

        if existing and (existing["fulfilled_at"] or "").strip():
            already_fulfilled = True
            eff_status = str(existing["status"] or "successful").strip().lower()
            pay_row = dict(existing)
            cursor.execute(
                "UPDATE payment_intents SET status = 'fulfilled', fulfilled_at = COALESCE(NULLIF(fulfilled_at, ''), ?) WHERE tx_ref = ?",
                (_utc_now_iso(), existing["tx_ref"]),
            )
            conn.commit()
        else:
            pay_id = existing["id"]
            eff_tx_ref = existing["tx_ref"]
            eff_ptype = str(existing["payment_type"] or payment_type).strip().lower()
            eff_target_id = str(existing["target_id"] or target_id).strip()
            eff_amount = float(existing["amount"] or amount)
            eff_status = status if status == "successful" else str(existing["status"] or status).strip().lower()
            if status == "successful" and str(existing["status"] or "").strip().lower() != "successful":
                new_tx_id = existing["transaction_id"] or ""
                if transaction_id and not str(new_tx_id).strip():
                    new_tx_id = transaction_id
                new_flw_ref = existing["flw_ref"] or ""
                if flw_ref and not str(new_flw_ref).strip():
                    new_flw_ref = flw_ref
                cursor.execute(
                    "UPDATE payments SET status = 'successful', transaction_id = ?, flw_ref = ? WHERE id = ?",
                    (new_tx_id, new_flw_ref, pay_id),
                )

            eff_meta = dict(raw_meta)
            if existing["metadata"]:
                try:
                    stored_meta = json.loads(existing["metadata"])
                    if isinstance(stored_meta, dict):
                        merged = dict(stored_meta)
                        merged.update(eff_meta)
                        eff_meta = merged
                except Exception:
                    pass

            utc_now = _utc_now()
            now_iso = _utc_now_iso()

            if eff_status == "successful":
                if eff_ptype == "submission" and eff_target_id:
                    cursor.execute("""
                    UPDATE submissions SET
                        payment_status = 'paid',
                        payment_tx_ref = ?,
                        payment_amount = ?
                    WHERE id = ?
                    """, (eff_tx_ref, eff_amount, eff_target_id))

                    cursor.execute("SELECT * FROM submissions WHERE id = ?", (eff_target_id,))
                    sub_check = cursor.fetchone()
                    if sub_check:
                        if sub_check["status"] in ("accepted", "approved"):
                            auto_approved, listing_row, sub_row = _approve_submission_with_cursor(
                                cursor, eff_target_id, make_featured=False
                            )
                        if not sub_row:
                            cursor.execute("SELECT * FROM submissions WHERE id = ?", (eff_target_id,))
                            fetched_sub = cursor.fetchone()
                            if fetched_sub:
                                sub_row = dict(fetched_sub)

                elif eff_ptype == "boost" and eff_target_id:
                    duration = str(eff_meta.get("duration") or "").strip().lower()
                    if not duration and eff_meta.get("days"):
                        days_map = {7: "1_week", 14: "2_weeks", 30: "1_month"}
                        try:
                            duration = days_map.get(int(eff_meta.get("days")), "1_month")
                        except (TypeError, ValueError):
                            duration = "1_month"
                    boost_spec = get_boost_pricing(duration or "1_month") or get_boost_pricing("1_month")
                    days = int(boost_spec["days"])

                    cursor.execute("SELECT featured_until FROM listings WHERE id = ?", (eff_target_id,))
                    l_row = cursor.fetchone()
                    base_dt = utc_now
                    if l_row and l_row["featured_until"]:
                        cur_fu = _parse_dt_utc(l_row["featured_until"])
                        if cur_fu and cur_fu > base_dt:
                            base_dt = cur_fu
                    new_boost_until = (base_dt + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
                    cursor.execute("""
                    UPDATE listings SET
                        promoted = 1,
                        featured_until = ?,
                        is_active = 1,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """, (new_boost_until, eff_target_id))
                    cursor.execute("SELECT * FROM listings WHERE id = ?", (eff_target_id,))
                    fetched_l = cursor.fetchone()
                    if fetched_l:
                        listing_row = dict(fetched_l)

                elif eff_ptype == "renewal" and eff_target_id:
                    renewal_spec = get_renewal_pricing("1_month") or {"days": 30}
                    renewal_days = int(renewal_spec.get("days", 30))

                    cursor.execute("SELECT expires_at FROM listings WHERE id = ?", (eff_target_id,))
                    l_row = cursor.fetchone()
                    base_dt = utc_now
                    if l_row and l_row["expires_at"]:
                        cur_exp = _parse_dt_utc(l_row["expires_at"])
                        if cur_exp and cur_exp > base_dt:
                            base_dt = cur_exp
                    new_exp = (base_dt + timedelta(days=renewal_days)).strftime("%Y-%m-%d")
                    cursor.execute("""
                    UPDATE listings SET
                        expires_at = ?,
                        subscription_status = 'active',
                        is_active = 1,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """, (new_exp, eff_target_id))
                    cursor.execute("SELECT * FROM listings WHERE id = ?", (eff_target_id,))
                    fetched_l = cursor.fetchone()
                    if fetched_l:
                        listing_row = dict(fetched_l)

                cursor.execute("UPDATE payments SET fulfilled_at = ? WHERE id = ?", (now_iso, pay_id))
                cursor.execute(
                    "UPDATE payment_intents SET status = 'fulfilled', fulfilled_at = ? WHERE tx_ref = ?",
                    (now_iso, eff_tx_ref),
                )
            cursor.execute("SELECT * FROM payments WHERE id = ?", (pay_id,))
            pay_row = dict(cursor.fetchone())
            conn.commit()
    finally:
        conn.close()

    if not already_fulfilled and pay_row:
        _sync_supabase_table_safe("payments", {
            "id": pay_row["id"],
            "tx_ref": pay_row["tx_ref"],
            "flw_ref": pay_row.get("flw_ref") or "",
            "transaction_id": pay_row.get("transaction_id") or "",
            "amount": float(pay_row.get("amount") or 0.0),
            "currency": pay_row.get("currency") or "NGN",
            "status": pay_row.get("status") or "successful",
            "payment_type": pay_row.get("payment_type") or "submission",
            "target_id": pay_row.get("target_id") or "",
            "customer_email": pay_row.get("customer_email") or "",
            "customer_name": pay_row.get("customer_name") or "",
            "customer_phone": pay_row.get("customer_phone") or "",
            "metadata": pay_row.get("metadata") or "{}",
        }, on_conflict="id")
    if sub_row:
        _sync_submission_safe(sub_row)
    if listing_row:
        _sync_listing_safe(listing_row)

    return {
        "success": (eff_status == "successful"),
        "already_processed": already_fulfilled,
        "already_fulfilled": already_fulfilled,
        "payment_id": pay_row["id"],
        "tx_ref": pay_row["tx_ref"],
        "payment_type": pay_row["payment_type"],
        "target_id": pay_row["target_id"],
        "amount": pay_row["amount"],
        "auto_approved": auto_approved,
    }


def record_payment(payment: dict) -> str:
    """Backward-compatible wrapper around idempotent fulfill_payment() returning payment_id."""
    return fulfill_payment(payment)["payment_id"]


def get_payment_by_tx_ref(tx_ref: str):
    """Retrieves a payment record by unique tx_ref."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM payments WHERE tx_ref = ?", (tx_ref,))
        row = cursor.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_payment_by_ref_or_id(tx_ref: str = None, transaction_id: str = None):
    """Checks payments table by tx_ref or transaction_id."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        if tx_ref:
            cursor.execute("SELECT * FROM payments WHERE tx_ref = ?", (tx_ref,))
            row = cursor.fetchone()
            if row:
                return dict(row)
        if transaction_id:
            cursor.execute("SELECT * FROM payments WHERE transaction_id = ?", (str(transaction_id),))
            row = cursor.fetchone()
            if row:
                return dict(row)
        return None
    finally:
        conn.close()


# ==========================================
# REVIEWS & MODERATION
# ==========================================

def create_review(user_id: str, listing_id: str, star_rating: int, comment: str) -> dict:
    """
    Inserts a new user review with status pending.
    Supports both unified users and legacy vendors sessions under PRAGMA foreign_keys = ON.
    Raises ValueError if listing_id or user_id does not exist.
    """
    review_id = "rev-" + str(uuid.uuid4())[:8]
    conn = get_connection()
    row = None
    user_sync_row = None
    try:
        cursor = conn.cursor()

        # Verify target listing exists so FK failure does not raise raw IntegrityError
        cursor.execute("SELECT id FROM listings WHERE id = ?", (listing_id,))
        if not cursor.fetchone():
            raise ValueError("Listing not found")

        # Ensure user_id exists in users table (mirror legacy vendors row if needed)
        effective_user_id = user_id
        cursor.execute("SELECT * FROM users WHERE id = ?", (user_id,))
        u_row = cursor.fetchone()
        if u_row:
            user_sync_row = dict(u_row)
        else:
            cursor.execute("SELECT * FROM vendors WHERE id = ?", (user_id,))
            v_row = cursor.fetchone()
            if not v_row:
                raise ValueError("User not found")
            cursor.execute("SELECT * FROM users WHERE LOWER(email) = LOWER(?)", (v_row["email"],))
            existing_u = cursor.fetchone()
            if existing_u:
                effective_user_id = existing_u["id"]
                user_sync_row = dict(existing_u)
            else:
                cursor.execute("""
                    INSERT INTO users (id, firebase_uid, email, display_name, photo_url)
                    VALUES (?, ?, ?, ?, '')
                """, (
                    v_row["id"],
                    f"vendor:{v_row['id']}",
                    v_row["email"],
                    v_row["business_name"] or "",
                ))
                cursor.execute("SELECT * FROM users WHERE id = ?", (v_row["id"],))
                user_sync_row = dict(cursor.fetchone())

        cursor.execute("""
        INSERT INTO reviews (id, user_id, listing_id, star_rating, comment, status)
        VALUES (?, ?, ?, ?, ?, 'pending')
        """, (review_id, effective_user_id, listing_id, int(star_rating), (comment or "").strip()))
        conn.commit()
        cursor.execute("SELECT * FROM reviews WHERE id = ?", (review_id,))
        row = dict(cursor.fetchone())
    finally:
        conn.close()

    if is_supabase_enabled():
        try:
            if user_sync_row:
                supabase_upsert("users", {
                    "id": user_sync_row["id"],
                    "firebase_uid": user_sync_row["firebase_uid"],
                    "email": user_sync_row["email"],
                    "display_name": user_sync_row.get("display_name") or "",
                    "photo_url": user_sync_row.get("photo_url") or "",
                }, on_conflict="id")
            supabase_sync_review({
                "id": review_id,
                "user_id": row["user_id"],
                "listing_id": listing_id,
                "star_rating": int(star_rating),
                "comment": row["comment"],
                "status": "pending",
                "admin_notes": "",
            })
        except Exception as e:
            print("[Supabase Sync Error] review:", e)

    return row


def get_public_reviews(listing_id: str) -> dict:
    """Fetches approved reviews for a listing (supporting users & legacy vendors) with PII stripped."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
        SELECT r.id, r.star_rating, r.comment, r.created_at,
               u.display_name, u.photo_url, u.email,
               v.business_name AS vendor_business_name, v.email AS vendor_email
        FROM reviews r
        LEFT JOIN users u ON r.user_id = u.id
        LEFT JOIN vendors v ON r.user_id = v.id
        WHERE r.listing_id = ? AND r.status = 'approved'
        ORDER BY r.created_at DESC
        """, (listing_id,))
        rows = [dict(r) for r in cursor.fetchall()]
    finally:
        conn.close()

    for r in rows:
        name = (r.get("display_name") or "").strip()
        if not name:
            name = (r.get("vendor_business_name") or "").strip()
        if not name and r.get("email"):
            name = r["email"].split("@")[0].capitalize()
        if not name and r.get("vendor_email"):
            name = r["vendor_email"].split("@")[0].capitalize()
        r["author_name"] = name or "Verified Visitor"
        # Strip all reviewer PII before returning publicly
        r.pop("email", None)
        r.pop("vendor_email", None)
        r.pop("vendor_business_name", None)

    avg_rating = 0.0
    if rows:
        avg_rating = round(sum(r["star_rating"] for r in rows) / len(rows), 1)

    return {
        "count": len(rows),
        "average_rating": avg_rating,
        "reviews": rows,
    }


def get_admin_pending_reviews() -> list[dict]:
    """Fetches all pending reviews for the editorial moderation desk (supporting users & legacy vendors)."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
        SELECT r.id, r.listing_id, r.star_rating, r.comment, r.status, r.created_at,
               COALESCE(NULLIF(u.email, ''), v.email, '') AS user_email,
               COALESCE(NULLIF(u.display_name, ''), NULLIF(v.business_name, ''), NULLIF(u.email, ''), v.email, 'User') AS user_name,
               l.name AS listing_name, l.area AS listing_area, l.category AS listing_category
        FROM reviews r
        LEFT JOIN users u ON r.user_id = u.id
        LEFT JOIN vendors v ON r.user_id = v.id
        LEFT JOIN listings l ON r.listing_id = l.id
        WHERE r.status = 'pending'
        ORDER BY r.created_at ASC
        """)
        rows = [dict(r) for r in cursor.fetchall()]
        return rows
    finally:
        conn.close()


def approve_review(review_id: str, admin_notes: str = "") -> bool:
    """Approves a review and updates the listing's average rating in listings table."""
    conn = get_connection()
    listing_row = None
    try:
        cursor = conn.cursor()
        cursor.execute("""
        UPDATE reviews
        SET status = 'approved', admin_notes = ?, resolved_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """, (admin_notes, review_id))
        if cursor.rowcount == 0:
            return False

        cursor.execute("SELECT listing_id FROM reviews WHERE id = ?", (review_id,))
        row = cursor.fetchone()
        if row and row["listing_id"]:
            lid = row["listing_id"]
            cursor.execute("SELECT AVG(star_rating) AS avg_stars FROM reviews WHERE listing_id = ? AND status = 'approved'", (lid,))
            avg_row = cursor.fetchone()
            if avg_row and avg_row["avg_stars"]:
                new_rating = f"{round(avg_row['avg_stars'], 1)}"
                cursor.execute("UPDATE listings SET rating = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (new_rating, lid))
            cursor.execute("SELECT * FROM listings WHERE id = ?", (lid,))
            fetched_l = cursor.fetchone()
            if fetched_l:
                listing_row = dict(fetched_l)

        conn.commit()
    finally:
        conn.close()

    if is_supabase_enabled():
        try:
            supabase_update_review_status(review_id, "approved")
        except Exception as e:
            print("[Supabase Sync Error] approve review:", e)
        _sync_listing_safe(listing_row)

    return True


def reject_review(review_id: str, admin_notes: str = "") -> bool:
    """Rejects a review."""
    conn = get_connection()
    success = False
    try:
        cursor = conn.cursor()
        cursor.execute("""
        UPDATE reviews
        SET status = 'rejected', admin_notes = ?, resolved_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """, (admin_notes, review_id))
        success = cursor.rowcount > 0
        conn.commit()
    finally:
        conn.close()

    if is_supabase_enabled() and success:
        try:
            supabase_update_review_status(review_id, "rejected")
        except Exception as e:
            print("[Supabase Sync Error] reject review:", e)

    return success


def delete_submission(submission_id: str) -> bool:
    """Permanently deletes a submission from SQLite and Supabase."""
    conn = get_connection()
    deleted = False
    try:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM submissions WHERE id = ?", (submission_id,))
        deleted = cursor.rowcount > 0
        conn.commit()
    finally:
        conn.close()

    if is_supabase_enabled() and deleted:
        try:
            safe_id = urllib.parse.quote(str(submission_id), safe="")
            _supabase_request("submissions", method="DELETE", params=f"id=eq.{safe_id}")
        except Exception as e:
            print("[Supabase Sync Error] delete submission:", e)

    return deleted


def get_all_contact_emails() -> list[dict]:
    """Returns deduplicated valid contact emails across submissions, listings, vendors, users, and requests."""
    from .validators import is_valid_email

    contacts_by_email: dict[str, dict] = {}

    def _add(raw_email: str, raw_name: str = ""):
        email = (raw_email or "").strip()
        if not email or not is_valid_email(email):
            return
        key = email.lower()
        name = (raw_name or "").strip()
        if key not in contacts_by_email:
            contacts_by_email[key] = {"email": email, "business_name": name}
        elif name and not contacts_by_email[key]["business_name"]:
            contacts_by_email[key]["business_name"] = name

    conn = get_connection()
    try:
        cursor = conn.cursor()
        for row in cursor.execute(
            "SELECT contact_email, business_name FROM submissions WHERE contact_email IS NOT NULL AND TRIM(contact_email) != '' ORDER BY created_at DESC"
        ).fetchall():
            _add(row["contact_email"], row["business_name"])

        for row in cursor.execute(
            "SELECT owner_email, name FROM listings WHERE owner_email IS NOT NULL AND TRIM(owner_email) != '' ORDER BY created_at DESC"
        ).fetchall():
            _add(row["owner_email"], row["name"])

        for row in cursor.execute(
            "SELECT email, business_name FROM vendors WHERE email IS NOT NULL AND TRIM(email) != '' ORDER BY created_at DESC"
        ).fetchall():
            _add(row["email"], row["business_name"])

        for row in cursor.execute(
            """
            SELECT u.email, COALESCE(NULLIF(TRIM(vp.business_name), ''), u.display_name, '') AS bname
            FROM users u
            LEFT JOIN vendor_profiles vp ON vp.user_id = u.id
            WHERE u.email IS NOT NULL AND TRIM(u.email) != ''
            ORDER BY u.created_at DESC
            """
        ).fetchall():
            _add(row["email"], row["bname"])

        for row in cursor.execute(
            "SELECT vendor_email FROM listing_requests WHERE vendor_email IS NOT NULL AND TRIM(vendor_email) != ''"
        ).fetchall():
            _add(row["vendor_email"], "")
    finally:
        conn.close()

    return sorted(contacts_by_email.values(), key=lambda c: c["email"].lower())


def wipe_all_platform_data() -> dict:
    """Wipes all operational rows from SQLite and Supabase so the platform starts completely fresh."""
    tables_sqlite = [
        "reviews",
        "review_subscribers",
        "listing_requests",
        "payments",
        "payment_intents",
        "sessions",
        "vendor_profiles",
        "vendors",
        "submissions",
        "listings",
        "users",
    ]
    deleted_counts = {}
    conn = get_connection()
    try:
        cursor = conn.cursor()
        for t in tables_sqlite:
            try:
                cursor.execute(f'DELETE FROM "{t}"')
                deleted_counts[t] = cursor.rowcount
            except Exception:
                deleted_counts[t] = 0
        conn.commit()
    finally:
        conn.close()

    if is_supabase_enabled():
        sb_tables = [
            "reviews",
            "review_subscribers",
            "listing_requests",
            "payments",
            "sessions",
            "vendor_profiles",
            "vendors",
            "submissions",
            "listings",
            "users",
        ]
        for t in sb_tables:
            pk = "token" if t == "sessions" else "id"
            try:
                _supabase_request(t, method="DELETE", params=f"{pk}=not.is.null")
            except Exception as e:
                print(f"[Supabase Sync Error] wipe {t}:", e)

    return deleted_counts
