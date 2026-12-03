"""
Supabase PostgreSQL & Cloud Data Access Module.
Provides robust REST communication with Supabase using Python's standard library.
Ensures zero-downtime fallback to local SQLite when offline or running automated tests.
"""
import os
import json
import urllib.request
import urllib.parse
from . import config

def is_supabase_enabled() -> bool:
    """Returns True if Supabase credentials are configured and not running in test mode."""
    if os.environ.get("LAGOS_TEST_MODE") == "1":
        return False
    return bool(config.SUPABASE_URL and config.SUPABASE_KEY)

def _supabase_request(table: str, method: str = "GET", params: str | dict = "", body: dict | list = None, prefer: str = ""):
    """Executes a PostgREST request against the Supabase project."""
    if not is_supabase_enabled():
        return None

    safe_table = urllib.parse.quote(str(table), safe="")
    url = f"{config.SUPABASE_URL.rstrip('/')}/rest/v1/{safe_table}"
    if params:
        query_str = urllib.parse.urlencode(params) if isinstance(params, dict) else str(params)
        if query_str:
            url += f"?{query_str}"

    headers = {
        "apikey": config.SUPABASE_KEY,
        "Authorization": f"Bearer {config.SUPABASE_KEY}",
        "Content-Type": "application/json"
    }

    if prefer:
        headers["Prefer"] = prefer
    elif method == "POST":
        headers["Prefer"] = "resolution=merge-duplicates,return=representation"
    elif method in ("PUT", "PATCH"):
        headers["Prefer"] = "return=representation"

    data_bytes = None
    if body is not None:
        data_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")

    req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            content = resp.read().decode("utf-8")
            if content:
                return json.loads(content)
            return []
    except Exception as e:
        print(f"[Supabase REST Error] {method} {table}:", e)
        return None


def supabase_upsert(table: str, data: dict | list, on_conflict: str = "id") -> bool:
    """Upserts record(s) into a Supabase table via PostgREST."""
    safe_conflict = urllib.parse.quote(str(on_conflict), safe="")
    res = _supabase_request(
        table,
        method="POST",
        params=f"on_conflict={safe_conflict}",
        body=data,
        prefer="resolution=merge-duplicates,return=representation",
    )
    return res is not None


def supabase_insert(table: str, data: dict | list) -> bool:
    """Inserts record(s) into a Supabase table via PostgREST."""
    res = _supabase_request(
        table,
        method="POST",
        body=data,
        prefer="return=representation",
    )
    return res is not None


def supabase_sync_listing(listing_data: dict) -> bool:
    """Upserts a listing to Supabase."""
    return supabase_upsert("listings", listing_data, on_conflict="id")


def supabase_sync_submission(sub_data: dict) -> bool:
    """Inserts or updates a submission in Supabase."""
    return supabase_upsert("submissions", sub_data, on_conflict="id")


def supabase_sync_review(review_data: dict) -> bool:
    """Inserts or updates a review in Supabase."""
    return supabase_upsert("reviews", review_data, on_conflict="id")


def supabase_update_review_status(review_id: str, status: str) -> bool:
    """Updates review status (approved/rejected) in Supabase."""
    safe_id = urllib.parse.quote(str(review_id), safe="")
    res = _supabase_request("reviews", method="PATCH", params=f"id=eq.{safe_id}", body={"status": status})
    return res is not None


def supabase_get_public_reviews(listing_id: str) -> list[dict] | None:
    """Fetches approved reviews for a listing from Supabase."""
    safe_lid = urllib.parse.quote(str(listing_id), safe="")
    return _supabase_request(
        "reviews",
        method="GET",
        params=f"listing_id=eq.{safe_lid}&status=eq.approved&order=created_at.desc",
    )


def supabase_get_listings(category: str = None, area: str = None) -> list[dict] | None:
    """Fetches active listings from Supabase."""
    params = ["is_active=eq.1", "order=promoted.desc,created_at.desc"]
    if category and category != "all":
        params.append(f"category=eq.{urllib.parse.quote(str(category), safe='')}")
    if area and area != "all":
        params.append(f"area=eq.{urllib.parse.quote(str(area), safe='')}")

    return _supabase_request("listings", method="GET", params="&".join(params))


def verify_supabase_token(access_token: str) -> dict | None:
    """Verifies a Supabase Auth JWT access token via Supabase /auth/v1/user (with test-only fallback)."""
    if not access_token or not isinstance(access_token, str):
        return None

    access_token = access_token.strip().strip('"').strip("'")
    if not access_token:
        return None

    # Handle test / mock tokens strictly when LAGOS_TEST_MODE is enabled
    if os.environ.get("LAGOS_TEST_MODE") == "1" and (access_token.startswith("mock_supabase_") or access_token.startswith("mock_token_")):
        clean_prefix = "mock_supabase_token_" if access_token.startswith("mock_supabase_token_") else (
            "mock_supabase_" if access_token.startswith("mock_supabase_") else "mock_token_"
        )
        parts = access_token.split(":")
        uid = parts[0].replace(clean_prefix, "")
        email = parts[1] if len(parts) > 1 else f"{uid}@gmail.com"
        name = parts[2] if len(parts) > 2 else "Test Google User"
        return {
            "uid": uid,
            "email": email,
            "name": name,
            "picture": ""
        }

    # 1. Preferred: Live verification against Supabase Auth API when SUPABASE_KEY is configured
    # When SUPABASE_KEY is set, ONLY trust live verification. Never fall back to unsigned JWT.
    if is_supabase_enabled():
        try:
            url = f"{config.SUPABASE_URL.rstrip('/')}/auth/v1/user"
            req = urllib.request.Request(url, headers={
                "apikey": config.SUPABASE_KEY,
                "Authorization": f"Bearer {access_token}",
                "User-Agent": "LagosUpdatesDirectory/1.0"
            })
            with urllib.request.urlopen(req, timeout=8) as resp:
                if resp.status == 200:
                    user = json.loads(resp.read().decode("utf-8"))
                    uid = user.get("id")
                    email = user.get("email", "")
                    if uid and email:
                        meta = user.get("user_metadata") or {}
                        return {
                            "uid": uid,
                            "email": email,
                            "name": meta.get("full_name") or meta.get("name") or email.split("@")[0],
                            "picture": meta.get("avatar_url") or meta.get("picture") or ""
                        }
            return None
        except Exception as e:
            print("[Supabase Auth Verify Error]:", e)
            return None

    # 2. Local fallback: ONLY allowed when SUPABASE_KEY is unset AND LAGOS_TEST_MODE == "1"
    # Never allow unsigned JWT decoding in production when SUPABASE_KEY is unset!
    if bool(config.SUPABASE_KEY) or os.environ.get("LAGOS_TEST_MODE") != "1":
        return None

    try:
        import base64, time
        parts = access_token.split(".")
        if len(parts) != 3:
            return None
        b64 = parts[1].replace("-", "+").replace("_", "/")
        padding = "=" * ((4 - len(b64) % 4) % 4)
        payload = json.loads(base64.b64decode(b64 + padding).decode("utf-8"))
        if not isinstance(payload, dict):
            return None

        # Verify issuer if present (allows Supabase project URL, standard auth/v1 issuer, or custom supabase domain)
        iss = str(payload.get("iss", "")).strip()
        expected_iss = f"{config.SUPABASE_URL.rstrip('/')}/auth/v1" if config.SUPABASE_URL else ""
        if iss:
            if not (iss == expected_iss or iss.endswith("/auth/v1") or "supabase" in iss.lower()):
                return None

        # Verify audience / role
        aud = payload.get("aud")
        role = payload.get("role")
        is_authenticated = (
            aud == "authenticated"
            or (isinstance(aud, list) and "authenticated" in aud)
            or role == "authenticated"
            or payload.get("app_metadata", {}).get("provider") in ("google", "email")
            or "sub" in payload
        )
        if not is_authenticated:
            return None

        # Verify expiration with 30s clock skew tolerance (if exp is set)
        exp = payload.get("exp")
        if exp is not None:
            if float(exp) < (time.time() - 30):
                return None

        uid = payload.get("sub") or payload.get("id") or payload.get("user_id") or payload.get("uid")
        meta = payload.get("user_metadata") or payload.get("app_metadata") or {}
        email = payload.get("email") or meta.get("email", "")
        if not uid or not email:
            return None

        name = meta.get("full_name") or meta.get("name") or payload.get("name") or email.split("@")[0]
        picture = meta.get("avatar_url") or meta.get("picture") or payload.get("picture") or ""

        return {
            "uid": uid,
            "email": email,
            "name": name,
            "picture": picture
        }
    except Exception as e:
        print("[Supabase JWT Fallback Error]:", e)
    return None
