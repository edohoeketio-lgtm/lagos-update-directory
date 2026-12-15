"""
Lagos Updates Directory — Unified HTTP Server & REST API.
Serves allowlisted static frontend + uploaded images, handles REST API routes
with SQLite/Supabase sync, strict auth/admin security, and server-authoritative payments.
"""
import hmac
import http.server
import json
import math
import os
import posixpath
import re
import threading
import urllib.parse
import uuid
from datetime import datetime

from . import config, validators
from .config import BASE_DIR, PORT
from .db import (
    apply_listing_boost,
    approve_review,
    approve_submission,
    authenticate_vendor,
    compute_authoritative_payment_spec,
    create_payment_intent,
    create_review,
    create_user_session,
    create_vendor_request,
    delete_listing,
    delete_submission,
    fulfill_payment,
    get_admin_pending_reviews,
    get_admin_vendor_requests,
    get_all_admin_listings,
    get_all_contact_emails,
    get_connection,
    get_listing_by_id,
    get_payment_by_ref_or_id,
    get_payment_by_tx_ref,
    get_payment_intent,
    get_public_reviews,
    get_recent_submission,
    get_user_by_firebase_uid,
    get_user_by_id,
    get_user_by_session,
    get_vendor_by_session,
    get_vendor_listings,
    get_vendor_profile_by_user_id,
    get_vendor_submissions,
    increment_listing_views,
    init_db,
    insert_submission,
    mark_submission_email_sent,
    query_listings,
    record_payment,
    register_vendor,
    reject_review,
    reject_submission,
    resolve_vendor_request,
    save_review_subscriber,
    save_vendor_profile,
    toggle_listing_active,
    toggle_listing_promoted,
    upsert_user,
    wipe_all_platform_data,
)
from .email_service import (
    dispatch_submission_email,
    send_account_creation_email,
    send_submission_accepted_email,
    send_submission_approved_email,
    send_submission_rejection_email,
    send_vendor_offer_email,
)
from .firebase_auth import verify_firebase_token
from .flutterwave import verify_flutterwave_transaction
from .rate_limiter import RateLimiter, limiter
from .supabase_db import _supabase_request, is_supabase_enabled, supabase_upsert, verify_supabase_token
from .validators import (
    is_valid_email,
    is_valid_rc_number,
    normalize_nigerian_phone,
    process_uploaded_photos,
    sanitize_text,
    validate_submission_payload,
)

# Per-IP sliding-window rate limiters for sensitive endpoints
admin_limiter = RateLimiter(limit=10, window_seconds=900)
login_limiter = RateLimiter(limit=15, window_seconds=900)
public_write_limiter = RateLimiter(limit=30, window_seconds=600)
view_limiter = RateLimiter(limit=120, window_seconds=600)
payment_limiter = RateLimiter(limit=40, window_seconds=900)
offer_broadcast_limiter = RateLimiter(limit=5, window_seconds=3600)

_HTML_ROUTE_MAP = {
    "/": "/index.html",
    "/index": "/index.html",
    "/index.html": "/index.html",
    "/directory": "/directory.html",
    "/directory.html": "/directory.html",
    "/listing": "/listing.html",
    "/listing.html": "/listing.html",
    "/vendor": "/vendor.html",
    "/vendor.html": "/vendor.html",
    "/admin": "/admin.html",
    "/admin.html": "/admin.html",
}

_STATIC_EXACT_ALLOWLIST = {"/data/listings.json", "/favicon.ico", "/robots.txt"}
_STATIC_CSS_RE = re.compile(r"^/css/[A-Za-z0-9_./-]+\.(?:css|css\.map)$", re.IGNORECASE)
_STATIC_JS_RE = re.compile(r"^/js/[A-Za-z0-9_./-]+\.js$", re.IGNORECASE)
_STATIC_IMG_RE = re.compile(r"^/img/[A-Za-z0-9_./-]+\.(?:png|jpg|jpeg|webp|svg|ico|gif)$", re.IGNORECASE)
_UPLOADS_PATH_RE = re.compile(r"^/uploads/([A-Za-z0-9][A-Za-z0-9_.-]*\.(?:jpg|jpeg|png|webp))$", re.IGNORECASE)

_UPLOAD_MIME_MAP = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}

_HTML_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://checkout.flutterwave.com https://cdn.jsdelivr.net "
    "https://us.i.posthog.com https://us-assets.i.posthog.com https://www.gstatic.com "
    "https://www.googletagmanager.com; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com data:; "
    "img-src 'self' data: blob: https:; "
    "connect-src 'self' https://api.flutterwave.com https://*.supabase.co https://us.i.posthog.com "
    "https://identitytoolkit.googleapis.com https://securetoken.googleapis.com "
    "https://www.google-analytics.com https://*.google-analytics.com https://*.analytics.google.com https://www.googletagmanager.com; "
    "frame-src 'self' https://checkout.flutterwave.com https://*.flutterwave.com; "
    "frame-ancestors 'self'; "
    "base-uri 'self'; "
    "object-src 'none'"
)


def _send_email_async(fn, *args, on_success=None, **kwargs):
    """Dispatches transactional emails on a background daemon thread so HTTP responses never block."""
    def _runner():
        try:
            ok = fn(*args, **kwargs)
            if ok and callable(on_success):
                on_success()
        except Exception as exc:
            print(f"[Async Email Error] {getattr(fn, '__name__', fn)}: {exc}")

    t = threading.Thread(target=_runner, daemon=True)
    t.start()
    return t


def _trusted_proxies() -> frozenset[str]:
    raw = os.environ.get("TRUSTED_PROXIES", "")
    return frozenset(p.strip() for p in raw.split(",") if p.strip())


def extract_trusted_client_ip(remote_addr: str, x_forwarded_for: str = "") -> str:
    """
    Returns remote_addr unless remote_addr is explicitly configured in TRUSTED_PROXIES,
    in which case returns the rightmost non-trusted IP from X-Forwarded-For.
    """
    remote = (remote_addr or "127.0.0.1").strip() or "127.0.0.1"
    trusted = _trusted_proxies()
    if remote not in trusted or not x_forwarded_for:
        return remote
    hops = [h.strip() for h in x_forwarded_for.split(",") if h.strip()]
    for hop in reversed(hops):
        if hop not in trusted:
            return hop
    return hops[-1] if hops else remote


class DirectoryAppHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        if "directory" not in kwargs and len(args) < 4:
            kwargs["directory"] = BASE_DIR
        super().__init__(*args, **kwargs)

    # ----------------------------------
    # Response & Security Header Helpers
    # ----------------------------------

    def _reset_resp_headers_state(self):
        self._sent_headers_lower = set()
        self._resp_content_type = ""

    def _track_resp_header(self, keyword: str, value: str):
        if not hasattr(self, "_sent_headers_lower"):
            self._sent_headers_lower = set()
        kl = str(keyword).lower()
        self._sent_headers_lower.add(kl)
        if kl == "content-type":
            self._resp_content_type = str(value)

    def _ensure_security_headers(self):
        sent = getattr(self, "_sent_headers_lower", set())
        ctype = getattr(self, "_resp_content_type", "").lower()
        if "x-content-type-options" not in sent:
            self.send_header("X-Content-Type-Options", "nosniff")
        if "x-frame-options" not in sent:
            self.send_header("X-Frame-Options", "SAMEORIGIN")
        if "referrer-policy" not in sent:
            self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        if "permissions-policy" not in sent:
            self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if "strict-transport-security" not in sent:
            self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if "text/html" in ctype and "content-security-policy" not in sent:
            self.send_header("Content-Security-Policy", _HTML_CSP)

    def send_response(self, code, message=None):
        self._reset_resp_headers_state()
        super().send_response(code, message)

    def send_header(self, keyword, value):
        self._track_resp_header(keyword, value)
        super().send_header(keyword, value)

    def end_headers(self):
        self._ensure_security_headers()
        super().end_headers()

    def _allowed_cors_origin(self) -> str:
        origin = (self.headers.get("Origin") or "").strip()
        app_base = (getattr(config, "APP_BASE_URL", "") or "https://lagosupdates.com").strip()
        parsed_base = urllib.parse.urlparse(app_base)
        if parsed_base.scheme and parsed_base.netloc:
            app_origin = f"{parsed_base.scheme}://{parsed_base.netloc}"
            host = (parsed_base.hostname or "").lower()
            port_suffix = f":{parsed_base.port}" if parsed_base.port else ""
            allowed = {app_origin}
            if host == "lagosupdates.com":
                allowed.add(f"{parsed_base.scheme}://www.lagosupdates.com{port_suffix}")
            elif host == "www.lagosupdates.com":
                allowed.add(f"{parsed_base.scheme}://lagosupdates.com{port_suffix}")
        else:
            app_origin = "https://lagosupdates.com"
            allowed = {"https://lagosupdates.com", "https://www.lagosupdates.com"}

        if origin:
            if origin in allowed or re.fullmatch(
                r"https?://(?:localhost|127\.0\.0\.1)(?::\d{1,5})?", origin, re.IGNORECASE
            ):
                return origin
        return app_origin

    def send_json(self, status_code: int, data: dict):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", self._allowed_cors_origin())
        self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Admin-Key")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, HEAD, OPTIONS")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        req_path = str(getattr(self, "path", "") or "").split("?", 1)[0]
        if req_path.startswith(("/api/admin/", "/api/vendor/", "/api/auth/", "/api/payments/")):
            self.send_header("Cache-Control", "no-store, private")
            self.send_header("Pragma", "no-cache")
        self.end_headers()
        if (self.command or "").upper() != "HEAD":
            self.wfile.write(body)

    def _get_client_ip(self) -> str:
        raw_addr = self.client_address[0] if self.client_address else "127.0.0.1"
        xff = self.headers.get("X-Forwarded-For", "") if self.headers else ""
        return extract_trusted_client_ip(raw_addr, xff)

    # ----------------------------------
    # Authentication & Authorization
    # ----------------------------------

    def _extract_bearer_token(self) -> str:
        """Extracts token strictly from Authorization: Bearer <token> header only."""
        auth = (self.headers.get("Authorization") or "").strip()
        if len(auth) > 7 and auth[:7].lower() == "bearer ":
            return auth[7:].strip().strip('"').strip("'")
        return ""

    def get_authenticated_vendor(self):
        """Extracts Bearer token and resolves vendor or unified user session."""
        token = self._extract_bearer_token()
        if not token:
            return None

        vendor = get_vendor_by_session(token)
        if vendor:
            return vendor

        # Check Supabase Auth JWT (Google OAuth / Supabase Email)
        sb = verify_supabase_token(token)
        if sb:
            try:
                user = upsert_user(
                    firebase_uid=sb["uid"],
                    email=sb["email"],
                    display_name=sb.get("name", ""),
                    photo_url=sb.get("picture", ""),
                )
            except ValueError:
                return None
            vp = get_vendor_profile_by_user_id(user["id"]) or {}

            v_row = None
            conn = get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT * FROM vendors WHERE LOWER(email) = ?", (user["email"].lower().strip(),))
                v_row = cursor.fetchone()
            except Exception:
                v_row = None
            finally:
                conn.close()

            b_name = (
                vp.get("business_name")
                or (v_row["business_name"] if v_row and v_row["business_name"] else "")
                or user.get("display_name")
                or user["email"].split("@")[0]
            )
            wa = vp.get("whatsapp") or (v_row["whatsapp"] if v_row and v_row["whatsapp"] else "") or ""
            rc = (
                vp.get("cac_number")
                or (v_row["rc_number"] if v_row and "rc_number" in v_row.keys() and v_row["rc_number"] else "")
                or ""
            )

            return {
                "id": user["id"],
                "user_id": user["id"],
                "email": user["email"],
                "business_name": b_name,
                "whatsapp": wa,
                "rc_number": rc,
                "cac_number": rc,
            }

        # Check unified user session
        session_user = get_user_by_session(token)
        if session_user:
            vp = get_vendor_profile_by_user_id(session_user["id"]) or {}
            return {
                "id": session_user["id"],
                "user_id": session_user["id"],
                "email": session_user["email"],
                "business_name": vp.get("business_name") or session_user.get("display_name") or session_user["email"].split("@")[0],
                "whatsapp": vp.get("whatsapp", ""),
                "rc_number": vp.get("cac_number", ""),
                "cac_number": vp.get("cac_number", ""),
            }

        fb = verify_firebase_token(token)
        if fb:
            try:
                user = upsert_user(
                    firebase_uid=fb["uid"],
                    email=fb["email"],
                    display_name=fb.get("name", ""),
                    photo_url=fb.get("picture", ""),
                )
            except ValueError:
                return None
            vp = get_vendor_profile_by_user_id(user["id"]) or {}
            return {
                "id": user["id"],
                "user_id": user["id"],
                "email": user["email"],
                "business_name": vp.get("business_name") or user.get("display_name") or "",
                "whatsapp": vp.get("whatsapp", ""),
                "rc_number": vp.get("cac_number", ""),
                "cac_number": vp.get("cac_number", ""),
            }
        return None

    def get_authenticated_user(self):
        """Extracts Bearer token and resolves unified user or legacy vendor session."""
        token = self._extract_bearer_token()
        if not token:
            return None

        user = get_user_by_session(token)
        if user:
            return user

        sb = verify_supabase_token(token)
        if sb:
            try:
                return upsert_user(
                    firebase_uid=sb["uid"],
                    email=sb["email"],
                    display_name=sb.get("name", ""),
                    photo_url=sb.get("picture", ""),
                )
            except ValueError:
                return None

        firebase_user = verify_firebase_token(token)
        if firebase_user:
            try:
                return upsert_user(
                    firebase_uid=firebase_user["uid"],
                    email=firebase_user["email"],
                    display_name=firebase_user.get("name", ""),
                    photo_url=firebase_user.get("picture", ""),
                )
            except ValueError:
                return None

        vendor = get_vendor_by_session(token)
        if vendor:
            return vendor
        return None

    def get_request_path(self):
        """Parses strictly self.path (ignores spoofable X-Forwarded-Uri / X-Matched-Path headers)."""
        return urllib.parse.urlparse(self.path)

    def is_admin_authorized(self) -> bool:
        """Validates X-Admin-Key header ONLY against config.ADMIN_PASSKEY using constant-time digest."""
        expected = (getattr(config, "ADMIN_PASSKEY", "") or "").strip()
        key = (self.headers.get("X-Admin-Key") or "").strip()
        if not expected or not key:
            return False
        return hmac.compare_digest(key.encode("utf-8"), expected.encode("utf-8"))

    def _is_admin_ip_locked(self, client_ip: str) -> bool:
        import time
        cutoff = time.time() - admin_limiter.window
        with admin_limiter.lock:
            recent = [ts for ts in admin_limiter.requests.get(client_ip, []) if ts > cutoff]
            return len(recent) >= admin_limiter.limit

    def _check_admin_access(self) -> bool:
        client_ip = self._get_client_ip()
        if self._is_admin_ip_locked(client_ip):
            self.send_json(429, {"error": "Too many failed admin authentication attempts. Please try again later."})
            return False
        if self.is_admin_authorized():
            return True
        if not admin_limiter.is_allowed(client_ip):
            self.send_json(429, {"error": "Too many failed admin authentication attempts. Please try again later."})
            return False
        self.send_json(401, {"error": "Unauthorized: Invalid or missing editorial passkey."})
        return False

    def parse_json_body(self, max_size=20 * 1024 * 1024):
        raw_len = self.headers.get("Content-Length", "0")
        try:
            content_length = int(raw_len)
        except (TypeError, ValueError):
            return None
        if content_length <= 0 or content_length > max_size:
            return None
        try:
            raw = self.rfile.read(content_length)
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return None

    def parse_json_dict(self, allow_empty: bool = False, max_size: int = 20 * 1024 * 1024) -> tuple[dict | None, str | None]:
        """Parses request body strictly as a JSON object (dict)."""
        raw_len = self.headers.get("Content-Length", "0")
        try:
            content_length = int(raw_len)
        except (TypeError, ValueError):
            return None, "Invalid Content-Length header."
        if content_length < 0 or content_length > max_size:
            return None, "Invalid or oversized JSON payload."
        if content_length == 0:
            if allow_empty:
                return {}, None
            return None, "Invalid JSON payload."
        try:
            raw = self.rfile.read(content_length)
        except Exception:
            return None, "Invalid JSON payload."
        if not raw.strip():
            if allow_empty:
                return {}, None
            return None, "Invalid JSON payload."
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception:
            return None, "Invalid JSON payload."
        if not isinstance(parsed, dict):
            return None, "Invalid JSON payload."
        return parsed, None

    # ----------------------------------
    # HTTP Method Dispatchers
    # ----------------------------------

    def list_directory(self, path):
        """Disable directory indexing completely."""
        self.send_json(403, {"error": "Directory listing is forbidden."})
        return None

    def do_OPTIONS(self):
        """Handle CORS pre-flight."""
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", self._allowed_cors_origin())
        self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, HEAD, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Admin-Key")
        self.end_headers()

    def do_HEAD(self):
        return self.do_GET()

    def do_PUT(self):
        return self.send_json(405, {"error": "Method PUT not allowed."})

    def do_DELETE(self):
        return self.send_json(405, {"error": "Method DELETE not allowed."})

    def do_PATCH(self):
        return self.send_json(405, {"error": "Method PATCH not allowed."})

    # ----------------------------------
    # Static Allowlist & /uploads/
    # ----------------------------------

    def _serve_upload(self, basename: str):
        upload_root = os.path.realpath(validators.UPLOAD_DIR)
        target = os.path.realpath(os.path.join(upload_root, basename))
        try:
            if os.path.commonpath([upload_root, target]) != upload_root:
                return self.send_json(403, {"error": "Access denied."})
        except ValueError:
            return self.send_json(403, {"error": "Access denied."})

        if not os.path.isfile(target):
            return self.send_json(404, {"error": "Uploaded file not found."})

        ext = os.path.splitext(target)[1].lower()
        ctype = _UPLOAD_MIME_MAP.get(ext)
        if not ctype:
            return self.send_json(403, {"error": "Access denied."})

        try:
            with open(target, "rb") as f:
                data = f.read()
        except OSError:
            return self.send_json(404, {"error": "Uploaded file not found."})

        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if (self.command or "").upper() != "HEAD":
            self.wfile.write(data)

    def _serve_static_allowlisted(self, parsed):
        raw_p = parsed.path or "/"
        if "\\" in raw_p or "\x00" in raw_p:
            return self.send_json(403, {"error": "Access denied: Request for protected server resource."})

        decoded = raw_p
        for _ in range(2):
            if "\\" in decoded or "\x00" in decoded:
                return self.send_json(403, {"error": "Access denied: Request for protected server resource."})
            segs = [s for s in decoded.split("/") if s]
            if any(s in (".", "..") or s.startswith(".") for s in segs):
                return self.send_json(403, {"error": "Access denied: Request for protected server resource."})
            next_decoded = urllib.parse.unquote(decoded)
            if next_decoded == decoded:
                break
            decoded = next_decoded

        if "\\" in decoded or "\x00" in decoded:
            return self.send_json(403, {"error": "Access denied: Request for protected server resource."})
        segs = [s for s in decoded.split("/") if s]
        if any(s in (".", "..") or s.startswith(".") for s in segs):
            return self.send_json(403, {"error": "Access denied: Request for protected server resource."})

        if decoded == "/uploads" or decoded.startswith("/uploads/"):
            m_up = _UPLOADS_PATH_RE.fullmatch(decoded)
            if not m_up:
                return self.send_json(403, {"error": "Access denied: Request for protected server resource."})
            return self._serve_upload(m_up.group(1))

        norm = "/" + posixpath.normpath(decoded).lstrip("/")
        if norm in _HTML_ROUTE_MAP:
            target_path = _HTML_ROUTE_MAP[norm]
        elif norm in _STATIC_EXACT_ALLOWLIST:
            target_path = norm
        elif _STATIC_CSS_RE.fullmatch(norm) or _STATIC_JS_RE.fullmatch(norm) or _STATIC_IMG_RE.fullmatch(norm):
            target_path = norm
        else:
            return self.send_json(403, {"error": "Access denied: Request for protected server resource."})

        query_str = ("?" + parsed.query) if parsed.query else ""
        self.path = target_path + query_str
        if (self.command or "").upper() == "HEAD":
            return super().do_HEAD()
        return super().do_GET()

    # ----------------------------------
    # GET Routes
    # ----------------------------------

    def do_GET(self):
        parsed = self.get_request_path()
        path = parsed.path
        params = urllib.parse.parse_qs(parsed.query)

        if path == "/api/health":
            return self.send_json(200, {"status": "ok", "service": "lagos-directory-backend"})

        if path == "/api/payments/config":
            plans_public = {
                k: dict(v)
                for k, v in config.PLAN_PRICING.items()
                if k != "featured_1m"
            }
            return self.send_json(200, {
                "success": True,
                "public_key": getattr(config, "FLW_PUBLIC_KEY", ""),
                "currency": "NGN",
                "plans": plans_public,
                "boosts": {k: dict(v) for k, v in config.BOOST_PRICING.items()},
                "renewal": {k: dict(v) for k, v in config.RENEWAL_PRICING.items()},
            })

        if path == "/api/telemetry/config":
            return self.send_json(200, {
                "success": True,
                "api_key": getattr(config, "POSTHOG_API_KEY", ""),
                "api_host": getattr(config, "POSTHOG_API_HOST", ""),
                "ga_measurement_id": getattr(config, "GA_MEASUREMENT_ID", ""),
            })

        if path == "/api/auth/config":
            return self.send_json(200, {
                "success": True,
                "apiKey": getattr(config, "FIREBASE_API_KEY", ""),
                "authDomain": getattr(config, "FIREBASE_AUTH_DOMAIN", ""),
                "projectId": getattr(config, "FIREBASE_PROJECT_ID", ""),
                "appId": getattr(config, "FIREBASE_APP_ID", ""),
            })

        if path == "/api/auth/me":
            user = self.get_authenticated_user()
            if not user:
                return self.send_json(401, {"error": "Not authenticated."})
            user_id = user.get("id") or user.get("user_id")
            vendor_profile = get_vendor_profile_by_user_id(user_id) if user_id else None
            return self.send_json(200, {
                "success": True,
                "user": {
                    "id": user_id,
                    "email": user.get("email"),
                    "display_name": user.get("display_name") or user.get("business_name", ""),
                    "photo_url": user.get("photo_url", ""),
                    "has_vendor_profile": bool(vendor_profile or user.get("business_name")),
                    "vendor_profile": vendor_profile or ({
                        "business_name": user.get("business_name", ""),
                        "cac_number": user.get("rc_number", ""),
                        "whatsapp": user.get("whatsapp", ""),
                    } if user.get("business_name") else None),
                },
            })

        if path == "/api/listings":
            category = params.get("category", ["all"])[0]
            area = params.get("area", ["all"])[0]
            q = params.get("q", [""])[0]
            verified = params.get("verified", ["0"])[0] in ["1", "true"]
            featured = params.get("featured", ["0"])[0] in ["1", "true"]

            listings = query_listings(category=category, area=area, query=q, verified_only=verified, featured_only=featured)
            return self.send_json(200, {
                "success": True,
                "count": len(listings),
                "listings": listings,
            })

        m_rev = re.fullmatch(r"/api/listings/([^/]+)/reviews", path)
        if m_rev:
            listing_id = urllib.parse.unquote(m_rev.group(1)).strip()
            data = get_public_reviews(listing_id)
            return self.send_json(200, {
                "success": True,
                "listing_id": listing_id,
                **data,
            })

        m_list = re.fullmatch(r"/api/listings/([^/]+)", path)
        if m_list:
            listing_id = urllib.parse.unquote(m_list.group(1)).strip()
            item = get_listing_by_id(listing_id)
            if not item:
                return self.send_json(404, {"error": "Listing not found"})
            return self.send_json(200, {"success": True, "listing": item})

        m_sub_pub = re.fullmatch(r"/api/submissions/([^/]+)/public", path)
        if m_sub_pub:
            sub_id = urllib.parse.unquote(m_sub_pub.group(1)).strip()
            conn = get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT id, business_name, category, area, plan_tier, status, payment_status FROM submissions WHERE id = ?",
                    (sub_id,),
                )
                sub = cursor.fetchone()
            finally:
                conn.close()
            if not sub:
                return self.send_json(404, {"error": "Application not found"})
            sub_dict = dict(sub)
            tier = (sub_dict.get("plan_tier") or "verified").strip().lower()
            plan_spec = config.get_plan_pricing(tier) or config.get_plan_pricing("verified")
            sub_dict["amount"] = int(plan_spec["amount"])
            return self.send_json(200, {"success": True, "submission": sub_dict})

        if path == "/api/vendor/me":
            vendor = self.get_authenticated_vendor()
            if not vendor:
                return self.send_json(401, {"error": "Unauthorized. Please log in."})
            return self.send_json(200, {"success": True, "vendor": vendor})

        if path == "/api/vendor/listings":
            vendor = self.get_authenticated_vendor()
            if not vendor:
                return self.send_json(401, {"error": "Unauthorized. Please log in."})
            items = get_vendor_listings(vendor["email"], vendor.get("business_name", ""))
            return self.send_json(200, {"success": True, "listings": items})

        if path == "/api/vendor/submissions":
            vendor = self.get_authenticated_vendor()
            if not vendor:
                return self.send_json(401, {"error": "Unauthorized. Please log in."})
            subs = get_vendor_submissions(vendor["email"])
            return self.send_json(200, {"success": True, "submissions": subs})

        if path.startswith("/api/admin/"):
            if not self._check_admin_access():
                return

            if path == "/api/admin/listings":
                items = get_all_admin_listings()
                return self.send_json(200, {
                    "success": True,
                    "count": len(items),
                    "listings": items,
                })

            if path == "/api/admin/metrics":
                conn = get_connection()
                try:
                    cursor = conn.cursor()
                    today_str = datetime.now().strftime("%Y-%m-%d")

                    cursor.execute("SELECT COUNT(*) AS total FROM listings;")
                    total_listings = cursor.fetchone()["total"]

                    cursor.execute(
                        "SELECT COUNT(*) AS today FROM listings WHERE date(created_at) = date('now', 'localtime') OR date(created_at) = ?;",
                        (today_str,),
                    )
                    listings_today = cursor.fetchone()["today"]

                    cursor.execute("SELECT COUNT(*) AS featured FROM listings WHERE promoted = 1;")
                    total_featured = cursor.fetchone()["featured"]

                    cursor.execute("SELECT COUNT(*) AS pending FROM submissions WHERE status IN ('pending', 'accepted');")
                    total_pending = cursor.fetchone()["pending"]

                    cursor.execute(
                        "SELECT COUNT(*) AS apps_today FROM submissions WHERE (date(created_at) = date('now', 'localtime') OR date(created_at) = ?);",
                        (today_str,),
                    )
                    submissions_today = cursor.fetchone()["apps_today"]

                    cursor.execute("SELECT COUNT(*) AS pending_revs FROM reviews WHERE status = 'pending';")
                    pending_reviews = cursor.fetchone()["pending_revs"]
                finally:
                    conn.close()

                return self.send_json(200, {
                    "success": True,
                    "listings_today": listings_today,
                    "total_listings": total_listings,
                    "featured_spots": total_featured,
                    "total_pending": total_pending,
                    "submissions_today": submissions_today,
                    "pending_reviews": pending_reviews,
                })

            if path == "/api/admin/submissions":
                conn = get_connection()
                try:
                    cursor = conn.cursor()
                    cursor.execute("SELECT * FROM submissions ORDER BY created_at DESC LIMIT 50;")
                    rows = cursor.fetchall()
                finally:
                    conn.close()

                submissions = []
                for r in rows:
                    item = dict(r)
                    try:
                        item["photos"] = json.loads(item.get("photos") or "[]")
                    except Exception:
                        item["photos"] = []
                    submissions.append(item)
                return self.send_json(200, {"success": True, "count": len(submissions), "submissions": submissions})

            if path == "/api/admin/requests":
                reqs = get_admin_vendor_requests()
                return self.send_json(200, {"success": True, "requests": reqs})

            if path == "/api/admin/reviews":
                reviews = get_admin_pending_reviews()
                return self.send_json(200, {
                    "success": True,
                    "count": len(reviews),
                    "reviews": reviews,
                })

            if path == "/api/admin/contacts":
                contacts = get_all_contact_emails()
                return self.send_json(200, {
                    "success": True,
                    "count": len(contacts),
                    "contacts": contacts,
                })

            return self.send_json(404, {"error": "Endpoint not found."})

        if path == "/api" or path.startswith("/api/"):
            return self.send_json(404, {"error": "Endpoint not found."})

        return self._serve_static_allowlisted(parsed)

    # ----------------------------------
    # Ownership & Fulfillment Helpers
    # ----------------------------------

    def _verify_vendor_listing_ownership(self, listing_id: str, vendor: dict) -> tuple[bool, int, str]:
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT id, owner_email FROM listings WHERE id = ?", (listing_id,))
            row = cursor.fetchone()
        finally:
            conn.close()
        if not row:
            return False, 404, "Listing not found."
        owner_email = (row["owner_email"] or "").strip().lower()
        vendor_email = (vendor.get("email") or "").strip().lower()
        if not owner_email or not vendor_email or owner_email != vendor_email:
            return False, 403, "Forbidden: You do not own this listing."
        return True, 200, ""

    def _dispatch_post_fulfillment_emails(self, fulfill_res: dict, payment_type: str, target_id: str):
        auto = fulfill_res.get("auto_approved")
        if auto and not auto.get("already_approved") and auto.get("contact_email"):
            _send_email_async(
                send_submission_approved_email,
                auto["contact_email"],
                auto["business_name"],
                auto["listing_id"],
                auto.get("plan_tier", "verified"),
            )

        if payment_type == "submission" and target_id:
            conn = get_connection()
            sub_row = None
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT * FROM submissions WHERE id = ?", (target_id,))
                fetched = cursor.fetchone()
                if fetched:
                    sub_row = dict(fetched)
            finally:
                conn.close()
            if sub_row and not sub_row.get("email_sent"):
                photos_list = []
                try:
                    photos_list = json.loads(sub_row.get("photos") or "[]")
                except Exception:
                    photos_list = []
                _send_email_async(
                    dispatch_submission_email,
                    target_id,
                    sub_row,
                    photos_list,
                    on_success=lambda sid=target_id: mark_submission_email_sent(sid),
                )

    # ----------------------------------
    # POST Routes
    # ----------------------------------

    def do_POST(self):
        parsed = self.get_request_path()
        path = parsed.path

        # 1. Server-Authoritative Payment Intent
        if path == "/api/payments/intent":
            if not payment_limiter.is_allowed(self._get_client_ip()):
                return self.send_json(429, {"error": "Too many payment requests. Please wait a few minutes and try again."})
            body, err_msg = self.parse_json_dict(allow_empty=False)
            if body is None:
                return self.send_json(400, {"error": err_msg or "Invalid payment intent payload."})

            raw_ptype = body.get("payment_type")
            raw_tid = body.get("target_id")
            duration = body.get("duration")
            if (
                (raw_ptype is not None and not isinstance(raw_ptype, str))
                or (raw_tid is not None and (isinstance(raw_tid, bool) or not isinstance(raw_tid, (str, int))))
                or (duration is not None and not isinstance(duration, str))
            ):
                return self.send_json(400, {"error": "Invalid payment intent payload."})

            payment_type = (raw_ptype or "").strip().lower()
            target_id = str(raw_tid if raw_tid is not None else "").strip()
            metadata = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}

            if payment_type not in ("submission", "boost", "renewal"):
                return self.send_json(400, {"error": "Invalid payment_type. Must be submission, boost, or renewal."})

            actor = self.get_authenticated_vendor() or self.get_authenticated_user()

            if payment_type in ("boost", "renewal"):
                if not actor:
                    return self.send_json(401, {"error": "Authentication required."})
                if not target_id:
                    return self.send_json(400, {"error": "Listing ID is required."})
                ok, code, err_msg = self._verify_vendor_listing_ownership(target_id, actor)
                if not ok:
                    return self.send_json(code, {"error": err_msg})
            else:
                if not target_id:
                    return self.send_json(400, {"error": "Submission ID is required."})
                conn = get_connection()
                try:
                    cursor = conn.cursor()
                    cursor.execute(
                        "SELECT id, vendor_id, contact_email, status, payment_status FROM submissions WHERE id = ?",
                        (target_id,),
                    )
                    sub = cursor.fetchone()
                finally:
                    conn.close()
                if not sub:
                    return self.send_json(404, {"error": "Submission not found."})
                if sub["payment_status"] == "paid" or sub["status"] == "approved":
                    return self.send_json(409, {"error": "This submission has already been paid or approved."})
                if sub["status"] == "rejected":
                    return self.send_json(409, {"error": "Rejected submissions cannot be paid."})
                if actor:
                    actor_id = str(actor.get("id") or "")
                    actor_email = str(actor.get("email") or "").strip().lower()
                    sub_vid = str(sub["vendor_id"] or "")
                    sub_email = str(sub["contact_email"] or "").strip().lower()
                    if (sub_vid and sub_vid != actor_id) and (sub_email != actor_email):
                        return self.send_json(403, {"error": "Forbidden: You do not own this submission."})
                    if not sub_vid and sub_email and actor_email and sub_email != actor_email:
                        return self.send_json(403, {"error": "Forbidden: You do not own this submission."})
                elif sub["status"] != "accepted":
                    return self.send_json(401, {"error": "Authentication required."})

            spec, spec_err = compute_authoritative_payment_spec(
                payment_type,
                target_id,
                duration=duration,
                metadata=metadata,
            )
            if spec_err or not spec:
                err_low = (spec_err or "").lower()
                code = 404 if "not found" in err_low else 400
                return self.send_json(code, {"error": spec_err or "Invalid payment specification."})

            intent = create_payment_intent(
                payment_type=spec["payment_type"],
                target_id=spec["target_id"],
                expected_amount=spec["amount"],
                actor_id=(actor.get("id") if actor else ""),
                actor_email=(actor.get("email") if actor else ""),
                metadata=spec["metadata"],
            )
            amt_val = int(spec["amount"]) if float(spec["amount"]).is_integer() else float(spec["amount"])
            return self.send_json(200, {
                "success": True,
                "tx_ref": intent["tx_ref"],
                "amount": amt_val,
                "currency": spec["currency"],
                "payment_type": spec["payment_type"],
                "target_id": spec["target_id"],
                "metadata": spec["metadata"],
            })

        # 2. Flutterwave Payment Verification
        if path == "/api/payments/verify":
            if not payment_limiter.is_allowed(self._get_client_ip()):
                return self.send_json(429, {"error": "Too many payment verification requests. Please wait a few minutes."})
            body, err_msg = self.parse_json_dict(allow_empty=False)
            if body is None:
                return self.send_json(400, {"error": err_msg or "Missing payment verification payload."})

            raw_tx_id = body.get("transaction_id")
            raw_tx_ref = body.get("tx_ref")
            raw_ptype = body.get("payment_type")
            raw_tid = body.get("target_id")
            raw_dur = body.get("duration")
            if (
                isinstance(raw_tx_id, bool)
                or (raw_tx_id is not None and not isinstance(raw_tx_id, (str, int)))
                or (raw_tx_ref is not None and not isinstance(raw_tx_ref, str))
                or (raw_ptype is not None and not isinstance(raw_ptype, str))
                or isinstance(raw_tid, bool)
                or (raw_tid is not None and not isinstance(raw_tid, (str, int)))
                or (raw_dur is not None and not isinstance(raw_dur, str))
            ):
                return self.send_json(400, {"error": "Invalid payment verification payload."})

            transaction_id = str(raw_tx_id if raw_tx_id is not None else "").strip()
            tx_ref = (raw_tx_ref or "").strip()
            req_payment_type = (raw_ptype or "").strip().lower()
            req_target_id = str(raw_tid if raw_tid is not None else "").strip()
            client_expected_amount = body.get("expected_amount")
            customer = body.get("customer") if isinstance(body.get("customer"), dict) else {}
            req_metadata = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}

            if not transaction_id:
                return self.send_json(400, {"error": "Transaction ID is required."})

            # Check if this tx_ref or transaction_id has already been fulfilled
            existing_payment = get_payment_by_ref_or_id(tx_ref=tx_ref or None, transaction_id=transaction_id)
            if (
                existing_payment
                and str(existing_payment.get("status") or "").strip().lower() == "successful"
                and (existing_payment.get("fulfilled_at") or "").strip()
            ):
                if (req_payment_type and existing_payment.get("payment_type") and req_payment_type != existing_payment["payment_type"]) or (
                    req_target_id and existing_payment.get("target_id") and req_target_id != existing_payment["target_id"]
                ):
                    return self.send_json(400, {"error": "Payment reference does not match payment type or target."})
                return self.send_json(200, {
                    "success": True,
                    "already_processed": True,
                    "message": "Payment was already verified and processed.",
                    "payment_id": existing_payment["id"],
                    "amount": existing_payment["amount"],
                })

            # Resolve authoritative spec from server-side payment_intents or DB/config
            intent = get_payment_intent(tx_ref) if tx_ref else None
            if intent:
                if (req_payment_type and req_payment_type != intent["payment_type"]) or (
                    req_target_id and req_target_id != intent["target_id"]
                ):
                    return self.send_json(400, {"error": "Payment reference does not match payment_type or target_id."})
                auth_amount = float(intent["expected_amount"])
                if client_expected_amount is not None:
                    if isinstance(client_expected_amount, bool):
                        return self.send_json(400, {"error": "Invalid expected_amount."})
                    try:
                        cli_amt = float(client_expected_amount)
                    except (TypeError, ValueError, OverflowError):
                        return self.send_json(400, {"error": "Invalid expected_amount."})
                    if not math.isfinite(cli_amt) or cli_amt != auth_amount:
                        return self.send_json(400, {"error": "Client expected_amount does not match server payment intent."})
                auth_payment_type = intent["payment_type"]
                auth_target_id = intent["target_id"]
                auth_metadata = dict(intent.get("metadata") or {})
            else:
                eff_ptype = req_payment_type or "submission"
                meta_dur = req_metadata.get("duration") if isinstance(req_metadata.get("duration"), str) else None
                duration = meta_dur or raw_dur
                spec, spec_err = compute_authoritative_payment_spec(
                    eff_ptype,
                    req_target_id,
                    duration=duration,
                    metadata=req_metadata,
                )
                if spec_err or not spec:
                    code = 404 if "not found" in (spec_err or "").lower() else 400
                    return self.send_json(code, {"error": spec_err or "Invalid payment target or type."})
                auth_amount = float(spec["amount"])
                if client_expected_amount is not None:
                    if isinstance(client_expected_amount, bool):
                        return self.send_json(400, {"error": "Invalid expected_amount."})
                    try:
                        cli_amt = float(client_expected_amount)
                    except (TypeError, ValueError, OverflowError):
                        return self.send_json(400, {"error": "Invalid expected_amount."})
                    if not math.isfinite(cli_amt) or cli_amt != auth_amount:
                        return self.send_json(400, {"error": "Client expected_amount does not match authoritative pricing."})
                auth_payment_type = spec["payment_type"]
                auth_target_id = spec["target_id"]
                auth_metadata = dict(spec.get("metadata") or {})

            # Server-side verification with Flutterwave API against authoritative amount
            verified, tx_data = verify_flutterwave_transaction(
                transaction_id,
                expected_amount=auth_amount,
                expected_currency="NGN",
            )
            if not verified:
                return self.send_json(400, {
                    "success": False,
                    "error": tx_data.get("error", "Flutterwave transaction verification failed."),
                })

            flw_tx_ref = str(tx_data.get("tx_ref")).strip() if tx_data.get("tx_ref") is not None else ""
            if tx_ref and flw_tx_ref and flw_tx_ref != tx_ref:
                return self.send_json(400, {
                    "success": False,
                    "error": "Transaction reference mismatch with Flutterwave.",
                })

            flw_meta = tx_data.get("meta") if isinstance(tx_data.get("meta"), dict) else {}
            meta_ptype = str(flw_meta.get("payment_type") or "").strip().lower() if isinstance(flw_meta.get("payment_type"), str) else ""
            meta_tid = str(flw_meta.get("target_id") or "").strip() if isinstance(flw_meta.get("target_id"), (str, int)) and not isinstance(flw_meta.get("target_id"), bool) else ""
            if (meta_ptype and meta_ptype != auth_payment_type) or (meta_tid and meta_tid != auth_target_id):
                return self.send_json(400, {
                    "success": False,
                    "error": "Transaction metadata does not match payment type or target.",
                })

            # Guard against cross-target replay when tx_ref was omitted by validating flw_tx_ref against server intents/payments
            if not intent and flw_tx_ref:
                flw_intent = get_payment_intent(flw_tx_ref)
                if flw_intent:
                    try:
                        flw_intent_amt = float(flw_intent.get("expected_amount", 0))
                        if not math.isfinite(flw_intent_amt):
                            flw_intent_amt = -1.0
                    except (TypeError, ValueError, OverflowError):
                        flw_intent_amt = -1.0
                    if (
                        flw_intent.get("payment_type") != auth_payment_type
                        or flw_intent.get("target_id") != auth_target_id
                        or abs(flw_intent_amt - float(auth_amount)) > 1e-6
                    ):
                        return self.send_json(400, {
                            "success": False,
                            "error": "Transaction reference does not match payment intent.",
                        })
                    if isinstance(flw_intent.get("metadata"), dict):
                        merged_intent_meta = dict(flw_intent["metadata"])
                        merged_intent_meta.update(auth_metadata)
                        auth_metadata = merged_intent_meta
                existing_flw_pay = get_payment_by_ref_or_id(tx_ref=flw_tx_ref)
                if existing_flw_pay and (
                    (existing_flw_pay.get("payment_type") and existing_flw_pay["payment_type"] != auth_payment_type)
                    or (existing_flw_pay.get("target_id") and existing_flw_pay["target_id"] != auth_target_id)
                ):
                    return self.send_json(400, {
                        "success": False,
                        "error": "Transaction reference already used for another payment.",
                    })

            merged_meta = dict(flw_meta)
            merged_meta.update(auth_metadata)

            tx_customer = tx_data.get("customer") if isinstance(tx_data.get("customer"), dict) else {}
            final_tx_ref = tx_ref or flw_tx_ref or f"flw_tx_{transaction_id}"

            raw_flw_ref = tx_data.get("flw_ref")
            flw_ref_str = str(raw_flw_ref).strip() if raw_flw_ref is not None and not isinstance(raw_flw_ref, (dict, list, bool)) else ""
            raw_cust_email = customer.get("email") if isinstance(customer.get("email"), str) and customer.get("email").strip() else tx_customer.get("email")
            raw_cust_name = customer.get("name") if isinstance(customer.get("name"), str) and customer.get("name").strip() else tx_customer.get("name")
            raw_cust_phone = customer.get("phone") if isinstance(customer.get("phone"), str) and customer.get("phone").strip() else tx_customer.get("phone_number")

            try:
                recorded_amount = float(tx_data.get("amount", auth_amount))
                if not math.isfinite(recorded_amount):
                    recorded_amount = auth_amount
            except (TypeError, ValueError, OverflowError):
                recorded_amount = auth_amount

            payment_record = {
                "tx_ref": final_tx_ref,
                "flw_ref": flw_ref_str,
                "transaction_id": str(transaction_id),
                "amount": recorded_amount,
                "currency": str(tx_data.get("currency") or "NGN").strip().upper(),
                "status": "successful",
                "payment_type": auth_payment_type,
                "target_id": auth_target_id,
                "customer_email": raw_cust_email.strip() if isinstance(raw_cust_email, str) else "",
                "customer_name": raw_cust_name.strip() if isinstance(raw_cust_name, str) else "",
                "customer_phone": raw_cust_phone.strip() if isinstance(raw_cust_phone, str) else "",
                "metadata": merged_meta,
            }

            fulfill_res = fulfill_payment(payment_record)
            if not fulfill_res.get("already_processed"):
                self._dispatch_post_fulfillment_emails(fulfill_res, auth_payment_type, auth_target_id)

            return self.send_json(200, {
                "success": True,
                "already_processed": bool(fulfill_res.get("already_processed")),
                "message": "Payment verified and recorded successfully!",
                "payment_id": fulfill_res["payment_id"],
                "tx_ref": fulfill_res["tx_ref"],
                "flw_ref": payment_record["flw_ref"],
                "amount": fulfill_res["amount"],
                "payment_type": auth_payment_type,
                "target_id": auth_target_id,
            })

        # 3. Fail-Closed Flutterwave Webhook
        if path == "/api/payments/webhook":
            expected_hash = (getattr(config, "FLW_SECRET_HASH", "") or "").strip()
            verif_hash = (self.headers.get("verif-hash") or "").strip()
            if not expected_hash or not verif_hash or not hmac.compare_digest(
                verif_hash.encode("utf-8"), expected_hash.encode("utf-8")
            ):
                return self.send_json(401, {"error": "Unauthorized: Invalid Flutterwave webhook signature."})

            body, err_msg = self.parse_json_dict(allow_empty=False)
            if body is None:
                return self.send_json(400, {"error": err_msg or "Invalid webhook payload."})

            event = body.get("event")
            data = body.get("data") or {}
            if not isinstance(data, dict):
                data = {}
            meta = data.get("meta") or {}
            if not isinstance(meta, dict):
                meta = {}
            customer = data.get("customer") or {}
            if not isinstance(customer, dict):
                customer = {}

            raw_wh_status = data.get("status")
            wh_status = raw_wh_status.strip().lower() if isinstance(raw_wh_status, str) else ""
            if event == "charge.completed" and wh_status == "successful":
                raw_wh_tx_ref = data.get("tx_ref")
                tx_ref = raw_wh_tx_ref.strip() if isinstance(raw_wh_tx_ref, str) else ""
                if tx_ref:
                    intent = get_payment_intent(tx_ref)
                    if intent:
                        auth_ptype = intent["payment_type"]
                        auth_target_id = intent["target_id"]
                        auth_amount = float(intent["expected_amount"])
                        merged_meta = dict(meta)
                        merged_meta.update(intent.get("metadata") or {})
                    else:
                        req_ptype = meta.get("payment_type").strip().lower() if isinstance(meta.get("payment_type"), str) else ""
                        raw_meta_tid = meta.get("target_id")
                        req_tid = str(raw_meta_tid).strip() if isinstance(raw_meta_tid, (str, int)) and not isinstance(raw_meta_tid, bool) else ""
                        if not req_tid:
                            return self.send_json(200, {"status": "ok"})
                        meta_dur = meta.get("duration") if isinstance(meta.get("duration"), str) else None
                        spec, spec_err = compute_authoritative_payment_spec(
                            req_ptype or "submission",
                            req_tid,
                            duration=meta_dur,
                            metadata=meta,
                        )
                        if spec_err or not spec:
                            return self.send_json(200, {"status": "ignored"})
                        auth_ptype = spec["payment_type"]
                        auth_target_id = spec["target_id"]
                        auth_amount = float(spec["amount"])
                        merged_meta = dict(meta)
                        merged_meta.update(spec.get("metadata") or {})

                    raw_curr = data.get("currency")
                    currency = (raw_curr.strip().upper() if isinstance(raw_curr, str) and raw_curr.strip() else "NGN")
                    raw_amt = data.get("amount")
                    if isinstance(raw_amt, bool):
                        paid_amount = 0.0
                    else:
                        try:
                            paid_amount = float(raw_amt if raw_amt is not None else 0.0)
                        except (TypeError, ValueError, OverflowError):
                            paid_amount = 0.0

                    if currency != "NGN" or not math.isfinite(paid_amount) or paid_amount < auth_amount:
                        return self.send_json(400, {"error": "Webhook payment amount or currency mismatch."})

                    raw_id = data.get("id")
                    tx_id_str = (
                        str(raw_id).strip()
                        if raw_id is not None and not isinstance(raw_id, (dict, list, bool))
                        else ""
                    )
                    raw_wh_flw_ref = data.get("flw_ref")
                    wh_flw_ref_str = (
                        str(raw_wh_flw_ref).strip()
                        if raw_wh_flw_ref is not None and not isinstance(raw_wh_flw_ref, (dict, list, bool))
                        else ""
                    )

                    fulfill_res = fulfill_payment({
                        "tx_ref": tx_ref,
                        "flw_ref": wh_flw_ref_str,
                        "transaction_id": tx_id_str,
                        "amount": paid_amount,
                        "currency": currency,
                        "status": "successful",
                        "payment_type": auth_ptype,
                        "target_id": auth_target_id,
                        "customer_email": customer.get("email").strip() if isinstance(customer.get("email"), str) else "",
                        "customer_name": customer.get("name").strip() if isinstance(customer.get("name"), str) else "",
                        "customer_phone": customer.get("phone_number").strip() if isinstance(customer.get("phone_number"), str) else "",
                        "metadata": merged_meta,
                    })
                    if not fulfill_res.get("already_processed"):
                        self._dispatch_post_fulfillment_emails(fulfill_res, auth_ptype, auth_target_id)

            return self.send_json(200, {"status": "ok"})

        # 4. Unified User Authentication & Logout
        if path == "/api/auth/verify":
            body, err_msg = self.parse_json_dict(allow_empty=True)
            if body is None:
                return self.send_json(400, {"error": err_msg or "Invalid JSON payload."})
            raw_token = body.get("id_token")
            if raw_token is not None and not isinstance(raw_token, str):
                return self.send_json(400, {"error": "Invalid id_token."})
            id_token = (raw_token or "").strip()
            if not id_token:
                id_token = self._extract_bearer_token()
            if not id_token:
                return self.send_json(400, {"error": "Missing id_token."})

            decoded = None
            try:
                parts_jwt = id_token.split(".")
                if len(parts_jwt) == 3:
                    import base64 as _b64
                    pad = "=" * ((4 - len(parts_jwt[1]) % 4) % 4)
                    raw_p = _b64.b64decode(parts_jwt[1].replace("-", "+").replace("_", "/") + pad)
                    iss_hint = str(json.loads(raw_p.decode("utf-8")).get("iss") or "").lower()
                    if "supabase" in iss_hint or iss_hint.endswith("/auth/v1"):
                        decoded = verify_supabase_token(id_token) or verify_firebase_token(id_token)
            except Exception:
                decoded = None
            if decoded is None:
                decoded = verify_firebase_token(id_token) or verify_supabase_token(id_token)
            if not decoded:
                return self.send_json(401, {"error": "Invalid or expired authentication token."})

            email = (decoded.get("email") or "").strip()
            if not email:
                return self.send_json(401, {"error": "Verified token missing email claim."})

            body_name = body.get("display_name") if isinstance(body.get("display_name"), str) else ""
            body_pic = body.get("photo_url") if isinstance(body.get("photo_url"), str) else ""
            name = decoded.get("name") or body_name
            picture = decoded.get("picture") or body_pic
            try:
                user = upsert_user(
                    firebase_uid=decoded["uid"],
                    email=email,
                    display_name=name,
                    photo_url=picture,
                )
            except ValueError as exc:
                return self.send_json(409, {"error": str(exc)})

            vendor_profile = get_vendor_profile_by_user_id(user["id"])
            session_token = create_user_session(user["id"])

            return self.send_json(200, {
                "success": True,
                "session_token": session_token,
                "user": {
                    "id": user["id"],
                    "firebase_uid": user["firebase_uid"],
                    "email": user["email"],
                    "display_name": user["display_name"],
                    "photo_url": user["photo_url"],
                    "has_vendor_profile": bool(vendor_profile),
                    "vendor_profile": vendor_profile,
                },
            })

        if path in ("/api/auth/logout", "/api/vendor/logout"):
            token = self._extract_bearer_token()
            if token:
                conn = get_connection()
                try:
                    cursor = conn.cursor()
                    cursor.execute("DELETE FROM sessions WHERE token = ?", (token,))
                    conn.commit()
                finally:
                    conn.close()
                if is_supabase_enabled():
                    try:
                        safe_tok = urllib.parse.quote(token, safe="")
                        _supabase_request("sessions", method="DELETE", params=f"token=eq.{safe_tok}")
                    except Exception as exc:
                        print("[Supabase Sync Error] logout session:", exc)
            return self.send_json(200, {"success": True, "message": "Signed out successfully."})

        if path == "/api/vendor/profile":
            user = self.get_authenticated_user()
            if not user:
                return self.send_json(401, {"error": "Authentication required to create a vendor profile."})
            body, err_msg = self.parse_json_dict(allow_empty=False)
            if body is None or not body:
                return self.send_json(400, {"error": err_msg or "Missing vendor profile payload."})

            raw_bname = body.get("business_name")
            raw_cac = body.get("cac_number") if body.get("cac_number") is not None else body.get("rc_number")
            raw_wa = body.get("whatsapp")
            if (
                (raw_bname is not None and not isinstance(raw_bname, str))
                or (raw_cac is not None and not isinstance(raw_cac, str))
                or (raw_wa is not None and not isinstance(raw_wa, str))
            ):
                return self.send_json(400, {"error": "Invalid vendor profile payload."})

            business_name = (raw_bname or "").strip()
            cac_number = (raw_cac or "").strip()
            whatsapp = (raw_wa or "").strip()

            if len(business_name) < 2:
                return self.send_json(422, {"error": "Business name is required (minimum 2 characters)."})
            if not is_valid_rc_number(cac_number):
                return self.send_json(422, {"error": "Valid CAC RC or BN number is required (e.g. RC 1849201 or BN 3829104)."})
            if not whatsapp:
                return self.send_json(422, {"error": "Valid WhatsApp contact number is required."})

            user_id = user.get("id") or user.get("user_id")
            profile = save_vendor_profile(
                user_id=user_id,
                business_name=business_name,
                cac_number=cac_number,
                whatsapp=whatsapp,
            )
            return self.send_json(200, {"success": True, "vendor_profile": profile})

        if path == "/api/reviews":
            user = self.get_authenticated_user()
            if not user:
                return self.send_json(401, {"error": "Authentication required. Please sign in to leave a review."})
            if not public_write_limiter.is_allowed(self._get_client_ip()):
                return self.send_json(429, {"error": "Too many review submissions. Please wait a few minutes."})
            body, err_msg = self.parse_json_dict(allow_empty=False)
            if body is None or not body:
                return self.send_json(400, {"error": err_msg or "Missing review payload."})

            raw_lid = body.get("listing_id")
            raw_comment = body.get("comment")
            if (
                isinstance(raw_lid, bool)
                or (raw_lid is not None and not isinstance(raw_lid, (str, int)))
                or (raw_comment is not None and not isinstance(raw_comment, str))
            ):
                return self.send_json(400, {"error": "Invalid review payload."})

            listing_id = str(raw_lid if raw_lid is not None else "").strip()
            raw_comment_str = (raw_comment or "").strip()
            comment = sanitize_text(raw_comment_str, max_len=2000)
            raw_rating = body.get("star_rating", 0)
            star_rating = 0
            if isinstance(raw_rating, bool):
                star_rating = 0
            elif isinstance(raw_rating, int):
                star_rating = raw_rating
            elif isinstance(raw_rating, float):
                if math.isfinite(raw_rating) and raw_rating.is_integer():
                    star_rating = int(raw_rating)
            elif isinstance(raw_rating, str):
                stripped_rating = raw_rating.strip()
                if stripped_rating:
                    try:
                        star_rating = int(stripped_rating)
                    except (ValueError, TypeError, OverflowError):
                        star_rating = 0

            if not listing_id:
                return self.send_json(422, {"error": "Listing ID is required."})
            if star_rating < 1 or star_rating > 5:
                return self.send_json(422, {"error": "Star rating must be between 1 and 5."})
            if len(comment) < 5:
                return self.send_json(422, {"error": "Review comment must be at least 5 characters."})
            if not get_listing_by_id(listing_id):
                return self.send_json(404, {"error": "Listing not found."})

            user_id = user.get("id") or user.get("user_id")
            try:
                review = create_review(user_id=user_id, listing_id=listing_id, star_rating=star_rating, comment=comment)
            except ValueError as exc:
                return self.send_json(422, {"error": str(exc)})

            return self.send_json(201, {
                "success": True,
                "message": "Thank you! Your review has been submitted for editorial moderation.",
                "review": review,
            })

        # 5. Vendor Auth Routes
        if path == "/api/vendor/register":
            body, err_msg = self.parse_json_dict(allow_empty=False)
            if body is None:
                return self.send_json(400, {"error": err_msg or "Business name, email, and password are required."})

            raw_email = body.get("email")
            raw_password = body.get("password")
            raw_bname = body.get("business_name")
            raw_wa = body.get("whatsapp")
            raw_rc = body.get("rc_number")
            if (
                (raw_email is not None and not isinstance(raw_email, str))
                or (raw_password is not None and not isinstance(raw_password, str))
                or (raw_bname is not None and not isinstance(raw_bname, str))
                or (raw_wa is not None and not isinstance(raw_wa, str))
                or (raw_rc is not None and not isinstance(raw_rc, str))
            ):
                return self.send_json(400, {"error": "Invalid registration field types."})

            email = (raw_email or "").strip().lower()
            password = raw_password or ""
            business_name = (raw_bname or "").strip()
            whatsapp = (raw_wa or "").strip()
            rc_number = (raw_rc or "").strip()

            if not email or not password or not business_name:
                return self.send_json(400, {"error": "Business name, email, and password are required."})
            if not is_valid_email(email):
                return self.send_json(422, {"error": "Please enter a valid email address."})
            if len(business_name) < 2:
                return self.send_json(422, {"error": "Business name must be at least 2 characters."})
            if len(password) < 8:
                return self.send_json(422, {"error": "Password must be at least 8 characters."})
            if len(password) > 128:
                return self.send_json(422, {"error": "Password must be 128 characters or fewer."})
            if rc_number and not is_valid_rc_number(rc_number):
                return self.send_json(422, {"error": "Invalid CAC RC or BN number format (e.g. RC 1849201 or BN 3829104)."})

            vendor_id, err = register_vendor(email, password, business_name, whatsapp, rc_number=rc_number)
            if err:
                status = 409 if "already" in err.lower() else 400
                return self.send_json(status, {"error": err})

            auth_res, auth_err = authenticate_vendor(email, password)
            if auth_err or not auth_res:
                return self.send_json(500, {"error": "Account created, but session initialization failed. Please log in."})

            _send_email_async(
                send_account_creation_email,
                {
                    "business_name": business_name,
                    "rc_number": rc_number,
                    "email": email,
                },
            )

            return self.send_json(201, {
                "success": True,
                "message": "Account created successfully!",
                "token": auth_res["token"],
                "vendor": auth_res["vendor"],
            })

        if path == "/api/vendor/login":
            client_ip = self._get_client_ip()
            import time as _time
            cutoff = _time.time() - login_limiter.window
            with login_limiter.lock:
                recent_fails = [ts for ts in login_limiter.requests.get(client_ip, []) if ts > cutoff]
                if len(recent_fails) >= login_limiter.limit:
                    return self.send_json(429, {"error": "Too many failed login attempts. Please try again in 15 minutes."})
            body, err_msg = self.parse_json_dict(allow_empty=False)
            if body is None:
                return self.send_json(400, {"error": err_msg or "Email and password are required."})
            email = body.get("email")
            password = body.get("password")
            if not isinstance(email, str) or not isinstance(password, str) or not email.strip() or not password:
                return self.send_json(400, {"error": "Email and password are required."})
            if len(password) > 128:
                login_limiter.is_allowed(client_ip)
                return self.send_json(401, {"error": "Invalid email or password."})
            auth_res, err = authenticate_vendor(email, password)
            if err or not auth_res:
                login_limiter.is_allowed(client_ip)
                return self.send_json(401, {"error": "Invalid email or password."})
            return self.send_json(200, {
                "success": True,
                "message": "Welcome back!",
                "token": auth_res["token"],
                "vendor": auth_res["vendor"],
            })

        # 6. Vendor Listing Actions (Strict Ownership Enforcement)
        m_v_edit = re.fullmatch(r"/api/vendor/listings/([^/]+)/request-edit", path)
        if m_v_edit:
            vendor = self.get_authenticated_vendor()
            if not vendor:
                return self.send_json(401, {"error": "Unauthorized"})
            listing_id = urllib.parse.unquote(m_v_edit.group(1)).strip()
            ok, code, err_msg = self._verify_vendor_listing_ownership(listing_id, vendor)
            if not ok:
                return self.send_json(code, {"error": err_msg})
            body, err_msg = self.parse_json_dict(allow_empty=True)
            if body is None:
                return self.send_json(400, {"error": err_msg or "Invalid JSON payload."})
            req_id = create_vendor_request(listing_id, "edit", vendor["email"], vendor.get("whatsapp", ""), body)
            return self.send_json(200, {
                "success": True,
                "request_id": req_id,
                "message": "Your edits have been submitted for Lagos Updates verification. They will go live upon approval.",
            })

        m_v_del = re.fullmatch(r"/api/vendor/listings/([^/]+)/request-delete", path)
        if m_v_del:
            vendor = self.get_authenticated_vendor()
            if not vendor:
                return self.send_json(401, {"error": "Unauthorized"})
            listing_id = urllib.parse.unquote(m_v_del.group(1)).strip()
            ok, code, err_msg = self._verify_vendor_listing_ownership(listing_id, vendor)
            if not ok:
                return self.send_json(code, {"error": err_msg})
            body, err_msg = self.parse_json_dict(allow_empty=True)
            if body is None:
                return self.send_json(400, {"error": err_msg or "Invalid JSON payload."})
            req_id = create_vendor_request(listing_id, "delete", vendor["email"], vendor.get("whatsapp", ""), body)
            return self.send_json(200, {
                "success": True,
                "request_id": req_id,
                "message": "Deletion request received. Lagos Updates admin will verify and complete removal.",
            })

        m_v_ren = re.fullmatch(r"/api/vendor/listings/([^/]+)/renew", path)
        if m_v_ren:
            vendor = self.get_authenticated_vendor()
            if not vendor:
                return self.send_json(401, {"error": "Unauthorized"})
            listing_id = urllib.parse.unquote(m_v_ren.group(1)).strip()
            ok, code, err_msg = self._verify_vendor_listing_ownership(listing_id, vendor)
            if not ok:
                return self.send_json(code, {"error": err_msg})
            body, err_msg = self.parse_json_dict(allow_empty=True)
            if body is None:
                return self.send_json(400, {"error": err_msg or "Invalid JSON payload."})
            req_id = create_vendor_request(listing_id, "renew", vendor["email"], vendor.get("whatsapp", ""), body)
            return self.send_json(200, {
                "success": True,
                "request_id": req_id,
                "message": "Standard listing renewal (₦30,000/month) requested. Lagos Updates team will verify and renew your status.",
            })

        m_v_boost = re.fullmatch(r"/api/vendor/listings/([^/]+)/boost", path)
        if m_v_boost:
            vendor = self.get_authenticated_vendor()
            if not vendor:
                return self.send_json(401, {"error": "Unauthorized"})
            listing_id = urllib.parse.unquote(m_v_boost.group(1)).strip()
            ok, code, err_msg = self._verify_vendor_listing_ownership(listing_id, vendor)
            if not ok:
                return self.send_json(code, {"error": err_msg})
            body, err_msg = self.parse_json_dict(allow_empty=True)
            if body is None:
                return self.send_json(400, {"error": err_msg or "Invalid JSON payload."})
            raw_dur = body.get("duration")
            if raw_dur is not None and not isinstance(raw_dur, str):
                return self.send_json(400, {"error": "Invalid boost duration. Choose 1_week, 2_weeks, or 1_month."})
            duration = (raw_dur or "1_month").strip().lower()
            boost_spec = config.get_boost_pricing(duration)
            if not boost_spec:
                return self.send_json(400, {"error": "Invalid boost duration. Choose 1_week, 2_weeks, or 1_month."})
            price_fmt = f"₦{int(boost_spec['amount']):,}"
            payload = {
                "duration": duration,
                "days": int(boost_spec["days"]),
                "price": price_fmt,
                "label": boost_spec["label"],
            }
            req_id = create_vendor_request(listing_id, "boost", vendor["email"], vendor.get("whatsapp", ""), payload)
            return self.send_json(200, {
                "success": True,
                "request_id": req_id,
                "message": f"Boost request ({boost_spec['label']} at {price_fmt}) submitted! Lagos Updates editors will verify and pin your listing.",
            })

        # 7. Public Listing Telemetry & Review Notifications
        m_view = re.fullmatch(r"/api/listings/([^/]+)/view", path)
        if m_view:
            if not view_limiter.is_allowed(self._get_client_ip()):
                return self.send_json(429, {"error": "Rate limit exceeded."})
            listing_id = urllib.parse.unquote(m_view.group(1)).strip()
            if not get_listing_by_id(listing_id):
                return self.send_json(404, {"error": "Listing not found."})
            new_views = increment_listing_views(listing_id)
            return self.send_json(200, {
                "success": True,
                "listing_id": listing_id,
                "views_count": new_views,
            })

        m_notify = re.fullmatch(r"/api/listings/([^/]+)/notify-reviews", path)
        if m_notify:
            if not public_write_limiter.is_allowed(self._get_client_ip()):
                return self.send_json(429, {"error": "Too many notification requests. Please wait a few minutes."})
            listing_id = urllib.parse.unquote(m_notify.group(1)).strip()
            if not get_listing_by_id(listing_id):
                return self.send_json(404, {"error": "Listing not found."})
            body, err_msg = self.parse_json_dict(allow_empty=False)
            if body is None:
                return self.send_json(400, {"error": err_msg or "Invalid JSON payload."})
            raw_phone = body.get("phone")
            if raw_phone is not None and not isinstance(raw_phone, str):
                return self.send_json(400, {"error": "Valid Nigerian phone number is required."})
            norm_phone = normalize_nigerian_phone((raw_phone or "").strip())
            if not norm_phone:
                return self.send_json(422, {"error": "Valid Nigerian phone number is required."})
            save_review_subscriber(listing_id, norm_phone)
            return self.send_json(200, {"success": True, "message": "Notification saved! We will notify you via WhatsApp."})

        # 8. Admin Actions (Strictly Protected)
        if path.startswith("/api/admin/"):
            if not self._check_admin_access():
                return

            m_req_app = re.fullmatch(r"/api/admin/requests/([^/]+)/approve", path)
            if m_req_app:
                req_id = urllib.parse.unquote(m_req_app.group(1)).strip()
                ok, err = resolve_vendor_request(req_id, "approve")
                if not ok:
                    status = 409 if "already" in (err or "").lower() else 404
                    return self.send_json(status, {"error": err})
                return self.send_json(200, {"success": True, "message": "Request approved and applied."})

            m_req_rej = re.fullmatch(r"/api/admin/requests/([^/]+)/reject", path)
            if m_req_rej:
                req_id = urllib.parse.unquote(m_req_rej.group(1)).strip()
                ok, err = resolve_vendor_request(req_id, "reject")
                if not ok:
                    status = 409 if "already" in (err or "").lower() else 404
                    return self.send_json(status, {"error": err})
                return self.send_json(200, {"success": True, "message": "Request rejected."})

            m_rev_app = re.fullmatch(r"/api/admin/reviews/([^/]+)/approve", path)
            if m_rev_app:
                rev_id = urllib.parse.unquote(m_rev_app.group(1)).strip()
                body, err_msg = self.parse_json_dict(allow_empty=True)
                if body is None:
                    return self.send_json(400, {"error": err_msg or "Invalid JSON payload."})
                raw_notes = body.get("admin_notes", "")
                if raw_notes is not None and not isinstance(raw_notes, str):
                    return self.send_json(400, {"error": "Invalid admin_notes."})
                admin_notes = raw_notes or ""
                ok = approve_review(rev_id, admin_notes)
                if not ok:
                    return self.send_json(404, {"error": "Review not found or could not be approved."})
                return self.send_json(200, {"success": True, "message": "Review approved and published."})

            m_rev_rej = re.fullmatch(r"/api/admin/reviews/([^/]+)/reject", path)
            if m_rev_rej:
                rev_id = urllib.parse.unquote(m_rev_rej.group(1)).strip()
                body, err_msg = self.parse_json_dict(allow_empty=True)
                if body is None:
                    return self.send_json(400, {"error": err_msg or "Invalid JSON payload."})
                raw_notes = body.get("admin_notes", "")
                if raw_notes is not None and not isinstance(raw_notes, str):
                    return self.send_json(400, {"error": "Invalid admin_notes."})
                admin_notes = raw_notes or ""
                ok = reject_review(rev_id, admin_notes)
                if not ok:
                    return self.send_json(404, {"error": "Review not found or could not be rejected."})
                return self.send_json(200, {"success": True, "message": "Review rejected."})

            m_adm_boost = re.fullmatch(r"/api/admin/listings/([^/]+)/boost", path)
            if m_adm_boost:
                listing_id = urllib.parse.unquote(m_adm_boost.group(1)).strip()
                params = urllib.parse.parse_qs(parsed.query)
                raw_days = params.get("days", ["30"])[0]
                try:
                    days = int(raw_days)
                except (TypeError, ValueError):
                    return self.send_json(400, {"error": "Invalid days parameter; must be 7, 14, or 30."})
                if days not in (7, 14, 30):
                    return self.send_json(400, {"error": "Invalid boost duration; days must be 7, 14, or 30."})

                conn = get_connection()
                try:
                    cursor = conn.cursor()
                    cursor.execute("SELECT id FROM listings WHERE id = ?", (listing_id,))
                    exists = cursor.fetchone()
                finally:
                    conn.close()
                if not exists:
                    return self.send_json(404, {"error": "Listing not found."})

                new_boost = apply_listing_boost(listing_id, days)
                return self.send_json(200, {
                    "success": True,
                    "featured_until": new_boost,
                    "message": f"Listing boosted as Featured for {days} days!",
                })

            m_adm_accept = re.fullmatch(r"/api/admin/submissions/([^/]+)/accept", path)
            if m_adm_accept:
                sub_id = urllib.parse.unquote(m_adm_accept.group(1)).strip()
                params = urllib.parse.parse_qs(parsed.query)

                conn = get_connection()
                sub = None
                updated_row = None
                try:
                    cursor = conn.cursor()
                    cursor.execute("SELECT * FROM submissions WHERE id = ?", (sub_id,))
                    sub = cursor.fetchone()
                    if not sub:
                        return self.send_json(404, {"error": "Submission not found"})
                    if sub["status"] == "approved" or sub["payment_status"] == "paid":
                        return self.send_json(409, {"error": "Submission has already been paid or approved."})

                    plan_param = (params.get("plan", [""])[0] or "").strip().lower()
                    featured_param = (params.get("featured", [""])[0] or "").strip().lower()
                    if plan_param:
                        norm_plan = "verified" if plan_param == "standard" else plan_param
                        if not config.get_plan_pricing(norm_plan):
                            return self.send_json(400, {"error": "Invalid plan parameter."})
                        plan_tier = norm_plan
                    elif featured_param in ("1", "true", "0", "false"):
                        plan_tier = "featured" if featured_param in ("1", "true") else "verified"
                    else:
                        raw_plan = str(sub["plan_tier"] or "verified").strip().lower()
                        plan_tier = "verified" if raw_plan == "standard" else raw_plan
                        if not config.get_plan_pricing(plan_tier):
                            plan_tier = "verified"

                    plan_spec = config.get_plan_pricing(plan_tier) or config.get_plan_pricing("verified")
                    amount_ngn = int(plan_spec["amount"])

                    cursor.execute(
                        "UPDATE submissions SET status = 'accepted', plan_tier = ?, payment_status = 'unpaid' WHERE id = ?",
                        (plan_tier, sub_id),
                    )
                    conn.commit()
                    cursor.execute("SELECT * FROM submissions WHERE id = ?", (sub_id,))
                    fetched = cursor.fetchone()
                    if fetched:
                        updated_row = dict(fetched)
                finally:
                    conn.close()

                if updated_row and is_supabase_enabled():
                    try:
                        supabase_upsert("submissions", {
                            "id": updated_row["id"],
                            "status": updated_row["status"],
                            "plan_tier": updated_row["plan_tier"],
                            "payment_status": updated_row["payment_status"],
                        }, on_conflict="id")
                    except Exception as exc:
                        print("[Supabase Sync Error] accept submission:", exc)

                safe_sub_id = urllib.parse.quote(str(sub_id), safe="")
                payment_url = f"{config.APP_BASE_URL}/vendor.html?action=pay&sub_id={safe_sub_id}"
                email_sent = False
                if sub["contact_email"]:
                    try:
                        email_sent = bool(send_submission_accepted_email(
                            sub["contact_email"],
                            sub["business_name"],
                            sub_id,
                            plan_tier=plan_tier,
                            amount_ngn=amount_ngn,
                            payment_url=payment_url,
                        ))
                        if email_sent:
                            mark_submission_email_sent(sub_id)
                    except Exception as exc:
                        print("[Accept Email Error]:", exc)
                        email_sent = False

                msg = (
                    f"Application accepted! Invoice and payment link dispatched to {sub['contact_email']}."
                    if email_sent
                    else f"Application accepted, but payment email to {sub['contact_email'] or 'vendor'} could not be delivered. Use Resend Invoice or copy the payment link."
                )

                return self.send_json(200, {
                    "success": True,
                    "email_sent": email_sent,
                    "payment_url": payment_url,
                    "message": msg,
                    "submission_id": sub_id,
                    "status": "accepted",
                    "plan_tier": plan_tier,
                    "amount": amount_ngn,
                })

            m_adm_approve = re.fullmatch(r"/api/admin/submissions/([^/]+)/approve", path)
            if m_adm_approve:
                sub_id = urllib.parse.unquote(m_adm_approve.group(1)).strip()
                params = urllib.parse.parse_qs(parsed.query)
                featured = params.get("featured", ["0"])[0] in ["1", "true"]

                result = approve_submission(sub_id, make_featured=featured)
                if not result:
                    return self.send_json(404, {"error": "Submission not found"})

                if not result.get("already_approved") and result.get("contact_email"):
                    _send_email_async(
                        send_submission_approved_email,
                        result.get("contact_email", ""),
                        result.get("business_name", ""),
                        result.get("listing_id", ""),
                        result.get("plan_tier", "verified"),
                    )

                return self.send_json(200, {
                    "success": True,
                    "already_approved": bool(result.get("already_approved")),
                    "message": "Business approved and published live to Lagos Updates Directory!",
                    "listing_id": result["listing_id"],
                    "promoted": result["promoted"],
                })

            m_adm_reject = re.fullmatch(r"/api/admin/submissions/([^/]+)/reject", path)
            if m_adm_reject:
                sub_id = urllib.parse.unquote(m_adm_reject.group(1)).strip()
                body, err_msg = self.parse_json_dict(allow_empty=True)
                if body is None:
                    return self.send_json(400, {"error": err_msg or "Invalid JSON payload."})
                raw_reason = body.get("reason")
                if raw_reason is not None and not isinstance(raw_reason, str):
                    return self.send_json(400, {"error": "Invalid rejection reason."})
                reason = (
                    raw_reason.strip()[:4000]
                    if raw_reason and raw_reason.strip()
                    else "Business does not meet Lagos Updates directory verification requirements or CAC registration could not be verified."
                )
                rej_info = reject_submission(sub_id, reason=reason)
                if not rej_info:
                    return self.send_json(404, {"error": "Submission not found"})
                if rej_info.get("contact_email"):
                    _send_email_async(
                        send_submission_rejection_email,
                        rej_info["contact_email"],
                        rej_info["business_name"],
                        rej_info.get("rc_number", ""),
                        rej_info.get("ref_id", sub_id[:8]),
                        reason,
                    )
                return self.send_json(200, {"success": True, "message": "Submission rejected."})

            m_adm_sub_del = re.fullmatch(r"/api/admin/submissions/([^/]+)/delete", path)
            if m_adm_sub_del:
                sub_id = urllib.parse.unquote(m_adm_sub_del.group(1)).strip()
                deleted = delete_submission(sub_id)
                if not deleted:
                    return self.send_json(404, {"error": "Submission not found"})
                return self.send_json(200, {"success": True, "message": "Submission permanently deleted."})

            if path == "/api/admin/reset-data":
                body, err_msg = self.parse_json_dict(allow_empty=False)
                if body is None:
                    return self.send_json(400, {"error": err_msg or "Invalid request payload."})
                if body.get("confirm") != "WIPE_ALL_DATA":
                    return self.send_json(400, {"error": "Confirmation token WIPE_ALL_DATA is required."})
                deleted_counts = wipe_all_platform_data()
                return self.send_json(200, {
                    "success": True,
                    "message": "All platform data has been wiped clean.",
                    "deleted": deleted_counts,
                })

            if path == "/api/admin/offers/send":
                body, err_msg = self.parse_json_dict(allow_empty=False)
                if body is None:
                    return self.send_json(400, {"error": err_msg or "Invalid request payload."})
                raw_to = body.get("to_email")
                raw_bname = body.get("business_name")
                raw_title = body.get("offer_title")
                raw_details = body.get("offer_details")
                raw_promo = body.get("promo_code")
                raw_send_all = body.get("send_to_all", False)
                if (
                    (raw_to is not None and not isinstance(raw_to, str))
                    or (raw_bname is not None and not isinstance(raw_bname, str))
                    or (raw_title is not None and not isinstance(raw_title, str))
                    or (raw_details is not None and not isinstance(raw_details, str))
                    or (raw_promo is not None and not isinstance(raw_promo, str))
                    or not isinstance(raw_send_all, bool)
                ):
                    return self.send_json(400, {"error": "Invalid offer payload field types."})
                to_email = (raw_to or "").strip()[:254]
                business_name = (raw_bname or "").strip()[:120]
                offer_title = (raw_title or "").strip()[:200]
                offer_details = (raw_details or "").strip()[:5000]
                promo_code = (raw_promo or "").strip()[:64]
                send_to_all = bool(raw_send_all)

                if not offer_title or not offer_details:
                    return self.send_json(400, {"error": "offer_title and offer_details are required."})

                if send_to_all:
                    if not offer_broadcast_limiter.is_allowed(self._get_client_ip()):
                        return self.send_json(429, {"error": "Broadcast rate limit reached (max 5 per hour). Please wait before sending another mass offer."})
                    contacts = get_all_contact_emails()
                    if not contacts:
                        return self.send_json(400, {"error": "No valid contact emails found on the contact list."})
                    sent_count = 0
                    failed_count = 0
                    for c in contacts:
                        ok = send_vendor_offer_email(
                            c["email"],
                            c.get("business_name") or business_name or "Lagos Updates Partner",
                            offer_title,
                            offer_details,
                            promo_code,
                        )
                        if ok:
                            sent_count += 1
                        else:
                            failed_count += 1
                    return self.send_json(200, {
                        "success": sent_count > 0,
                        "broadcast": True,
                        "total_recipients": len(contacts),
                        "sent_count": sent_count,
                        "failed_count": failed_count,
                        "message": f"Promotional offer dispatched to {sent_count} of {len(contacts)} contact(s) on your list.",
                    })

                if not to_email:
                    return self.send_json(400, {"error": "to_email, offer_title, and offer_details are required."})
                if not is_valid_email(to_email):
                    return self.send_json(422, {"error": "Invalid recipient email address."})

                sent = send_vendor_offer_email(to_email, business_name, offer_title, offer_details, promo_code)
                return self.send_json(200, {
                    "success": bool(sent),
                    "message": f"Promotional offer email dispatched to {to_email}.",
                })

            m_adm_active = re.fullmatch(r"/api/admin/listings/([^/]+)/toggle-active", path)
            if m_adm_active:
                listing_id = urllib.parse.unquote(m_adm_active.group(1)).strip()
                new_state = toggle_listing_active(listing_id)
                if new_state is None:
                    return self.send_json(404, {"error": "Listing not found"})
                return self.send_json(200, {
                    "success": True,
                    "is_active": bool(new_state),
                    "message": "Listing published live" if new_state else "Listing paused / hidden from public directory",
                })

            m_adm_prom = re.fullmatch(r"/api/admin/listings/([^/]+)/toggle-promoted", path)
            if m_adm_prom:
                listing_id = urllib.parse.unquote(m_adm_prom.group(1)).strip()
                new_state = toggle_listing_promoted(listing_id)
                if new_state is None:
                    return self.send_json(404, {"error": "Listing not found"})
                return self.send_json(200, {
                    "success": True,
                    "promoted": bool(new_state),
                    "message": "Listing set as Featured" if new_state else "Listing unfeatured",
                })

            m_adm_del = re.fullmatch(r"/api/admin/listings/([^/]+)/delete", path)
            if m_adm_del:
                listing_id = urllib.parse.unquote(m_adm_del.group(1)).strip()
                deleted = delete_listing(listing_id)
                if not deleted:
                    return self.send_json(404, {"error": "Listing not found"})
                return self.send_json(200, {"success": True, "message": "Listing permanently deleted"})

            return self.send_json(404, {"error": "Endpoint not found."})

        # 9. Business Onboarding Submission (Rate-Limited AFTER Validation & Idempotency)
        if path == "/api/submissions":
            vendor = self.get_authenticated_vendor()
            if not vendor:
                return self.send_json(401, {
                    "error": "Vendor account required. Please create an account or sign in to list your business."
                })

            data, err_msg = self.parse_json_dict(allow_empty=False, max_size=20 * 1024 * 1024)
            if data is None:
                return self.send_json(400, {"error": err_msg or "Invalid or oversized JSON payload (max 20MB)."})

            str_fields = (
                "business_name",
                "rc_number",
                "category",
                "area",
                "description",
                "price_range",
                "whatsapp",
                "instagram",
                "drive_link",
                "plan_tier",
                "contact_name",
                "contact_email",
            )
            for field in str_fields:
                if field in data and data[field] is not None and not isinstance(data[field], str):
                    return self.send_json(400, {"error": f"Invalid type for field '{field}'."})

            if "photos" in data and data["photos"] is not None:
                photos_val = data["photos"]
                if not isinstance(photos_val, list) or not all(isinstance(item, str) for item in photos_val):
                    return self.send_json(400, {"error": "Invalid type for field 'photos'."})

            is_valid, cleaned, error_msg = validate_submission_payload(data)
            if not is_valid:
                return self.send_json(422, {"error": error_msg})

            recent = get_recent_submission(cleaned["contact_email"], cleaned["business_name"], minutes=5)
            if recent:
                return self.send_json(200, {
                    "success": True,
                    "submission_id": recent["id"],
                    "message": "We already received your submission! Please complete payment to send it to review.",
                    "already_submitted": True,
                })

            client_ip = self._get_client_ip()
            if not limiter.is_allowed(client_ip):
                return self.send_json(429, {
                    "error": "Too many submissions. Please wait an hour before submitting another business."
                })

            temp_id = str(uuid.uuid4())
            saved_photos = process_uploaded_photos(cleaned.get("photos_raw", []), temp_id)

            try:
                submission_id = insert_submission(cleaned, saved_photos, vendor_id=vendor["id"])
            except Exception as e:
                print("[DB Error] Could not save submission:", e)
                return self.send_json(500, {"error": "Failed to save submission. Please try again."})

            return self.send_json(201, {
                "success": True,
                "submission_id": submission_id,
                "photos_count": len(saved_photos),
                "message": "Application draft created. Please complete payment to submit your business for verification.",
                "business_name": cleaned["business_name"],
                "rc_number": cleaned.get("rc_number", ""),
            })

        return self.send_json(404, {"error": "Endpoint not found."})


class _ThreadingHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def run_server(port=PORT):
    init_db()
    with _ThreadingHTTPServer(("", port), DirectoryAppHandler) as httpd:
        print(f"Lagos Updates Directory production server running on http://localhost:{port}")
        httpd.serve_forever()
