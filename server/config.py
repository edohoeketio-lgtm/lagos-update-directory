"""
Configuration for Lagos Updates Directory Backend.
Loads environment variables from os.environ and local .env file.
"""
import os

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_env_file(env_path: str = None):
    """Load key=value pairs from a .env file into os.environ (without overwriting existing vars)."""
    target_path = env_path or os.path.join(BASE_DIR, ".env")
    if not os.path.isfile(target_path):
        return
    try:
        with open(target_path, "r", encoding="utf-8") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                if k.startswith("export "):
                    k = k[7:].strip()
                v = v.strip()
                if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
                    v = v[1:-1]
                if k:
                    os.environ.setdefault(k, v)
    except Exception:
        pass


# Load local .env file if present (ignored by git)
load_env_file()

LAGOS_TEST_MODE = os.environ.get("LAGOS_TEST_MODE", "").strip() == "1"
APP_BASE_URL = (os.environ.get("APP_BASE_URL") or "https://lagosupdates.com/directory").strip().rstrip("/")

DB_PATH = os.environ.get("DB_PATH", os.path.join("/tmp", "directory.db") if os.environ.get("VERCEL") else os.path.join(BASE_DIR, "data", "directory.db"))
DATA_JSON_PATH = os.path.join(BASE_DIR, "data", "listings.json")

PORT = int(os.environ.get("PORT", 3000))
ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "vendors@lagosupdates.com")
SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT", 587))
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASS = os.environ.get("SMTP_PASS", "")

# Resend Transactional Email Provider (Primary)
RESEND_API_KEY = os.environ.get("RESEND_API_KEY", "")
RESEND_FROM_EMAIL = os.environ.get("RESEND_FROM_EMAIL", "Lagos Updates Directory <mail@lagosupdates.com>")

# Mailgun Transactional Email Provider (Optional legacy fallback)
MAILGUN_API_KEY = os.environ.get("MAILGUN_API_KEY", "")
MAILGUN_DOMAIN = os.environ.get("MAILGUN_DOMAIN", "")
MAILGUN_FROM_EMAIL = os.environ.get("MAILGUN_FROM_EMAIL", "Lagos Updates Directory <noreply@lagosupdates.com>")

# Firebase Auth Configuration
FIREBASE_PROJECT_ID = os.environ.get("FIREBASE_PROJECT_ID", "lagos-updates")
FIREBASE_API_KEY = os.environ.get("FIREBASE_API_KEY", "")
FIREBASE_AUTH_DOMAIN = os.environ.get("FIREBASE_AUTH_DOMAIN", "lagos-updates.firebaseapp.com")
FIREBASE_APP_ID = os.environ.get("FIREBASE_APP_ID", "")

RATE_LIMIT_SUBMISSIONS_PER_HOUR = int(os.environ.get("RATE_LIMIT_SUBMISSIONS_PER_HOUR", 10))

# Editorial Admin Passkey (fail-closed: empty string if unset)
ADMIN_PASSKEY = (os.environ.get("ADMIN_PASSKEY") or os.environ.get("ADMIN_PASSWORD") or "").strip()

# Flutterwave Payment Gateway Configuration
_TEST_FLW_PUBLIC_KEY = "FLWPUBK_TEST-907fc3ea1f385d5b0a3bd1c0d725a40d-X"
FLW_PUBLIC_KEY = (
    os.environ.get("FLW_PUBLIC_KEY", "").strip()
    or (_TEST_FLW_PUBLIC_KEY if LAGOS_TEST_MODE else "")
)
FLW_SECRET_KEY = os.environ.get("FLW_SECRET_KEY", "")
FLW_SECRET_HASH = os.environ.get("FLW_SECRET_HASH", "")
FLW_ENCRYPTION_KEY = os.environ.get("FLW_ENCRYPTION_KEY", "")
FLW_BASE_URL = os.environ.get("FLW_BASE_URL", "https://api.flutterwave.com/v3")

# PostHog & Google Analytics Telemetry Configuration
POSTHOG_API_KEY = os.environ.get("POSTHOG_API_KEY", "")
POSTHOG_API_HOST = os.environ.get("POSTHOG_API_HOST", "https://us.i.posthog.com")
GA_MEASUREMENT_ID = os.environ.get("GA_MEASUREMENT_ID", "").strip()

# Supabase Cloud Database & Storage Configuration
SUPABASE_URL = os.environ.get("SUPABASE_URL", "https://wpfyfommvhopjvwdzjsf.supabase.co")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY", "")
SUPABASE_STORAGE_BUCKET = os.environ.get("SUPABASE_STORAGE_BUCKET", "listing-photos")

# Authoritative Unified Pricing Model (NGN)
PLAN_PRICING = {
    "verified":    {"label": "Standard Verified Listing", "amount": 30000,  "active_days": 30, "featured_days": 0,  "promoted": False},
    "featured_1w": {"label": "1-Week Featured",           "amount": 35000,  "active_days": 30, "featured_days": 7,  "promoted": True},
    "featured_2w": {"label": "2-Week Featured",           "amount": 60000,  "active_days": 30, "featured_days": 14, "promoted": True},
    "featured":    {"label": "1-Month Featured",          "amount": 100000, "active_days": 30, "featured_days": 30, "promoted": True},
    "featured_1m": {"label": "1-Month Featured",          "amount": 100000, "active_days": 30, "featured_days": 30, "promoted": True},
}

BOOST_PRICING = {
    "1_week":  {"label": "1-Week Featured Boost",  "amount": 35000,  "days": 7},
    "2_weeks": {"label": "2-Week Featured Boost",  "amount": 60000,  "days": 14},
    "1_month": {"label": "1-Month Featured Boost", "amount": 100000, "days": 30},
}

RENEWAL_PRICING = {
    "1_month": {"label": "Monthly Listing Renewal", "amount": 30000, "days": 30},
}

# Optional temporary price override (e.g. PRICE_OVERRIDE_NGN=1000 for live gateway testing)
_raw_price_override = (os.environ.get("PRICE_OVERRIDE_NGN") or "").strip()
PRICE_OVERRIDE_NGN = 0
if _raw_price_override and not LAGOS_TEST_MODE:
    try:
        _ov = int(_raw_price_override)
        if _ov > 0:
            PRICE_OVERRIDE_NGN = _ov
            for _tbl in (PLAN_PRICING, BOOST_PRICING, RENEWAL_PRICING):
                for _item in _tbl.values():
                    _item["amount"] = _ov
    except ValueError:
        PRICE_OVERRIDE_NGN = 0


def get_plan_pricing(plan_key: str = None) -> dict | None:
    if plan_key is None or not str(plan_key).strip():
        return dict(PLAN_PRICING["verified"])
    key = str(plan_key).strip().lower()
    if key == "standard":
        key = "verified"
    item = PLAN_PRICING.get(key)
    return dict(item) if item is not None else None


def get_boost_pricing(duration_key: str = None) -> dict | None:
    if duration_key is None or not str(duration_key).strip():
        return dict(BOOST_PRICING["1_month"])
    key = str(duration_key).strip().lower()
    item = BOOST_PRICING.get(key)
    return dict(item) if item is not None else None


def get_renewal_pricing(period_key: str = None) -> dict | None:
    if period_key is None or not str(period_key).strip():
        return dict(RENEWAL_PRICING["1_month"])
    key = str(period_key).strip().lower()
    if key == "renewal":
        key = "1_month"
    item = RENEWAL_PRICING.get(key)
    return dict(item) if item is not None else None
