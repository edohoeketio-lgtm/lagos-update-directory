"""
Firebase Auth Token Verification for Lagos Updates Directory.
Validates Firebase ID tokens using Google's public tokeninfo endpoint,
with zero external runtime dependencies.
"""
import urllib.request
import urllib.parse
import json
import os
import time
from . import config


def verify_firebase_token(id_token: str) -> dict | None:
    """
    Verifies a Firebase ID token.
    Returns decoded token dictionary with 'uid', 'email', 'name', 'picture', 'email_verified' if valid,
    or None if verification fails.
    """
    if not id_token or not isinstance(id_token, str):
        return None

    id_token = id_token.strip()
    if not id_token:
        return None

    # Handle test / mock tokens strictly in test mode for local testing and CI
    if os.environ.get("LAGOS_TEST_MODE") == "1" and (
        id_token.startswith("mock_token_")
        or id_token.startswith("mock_supabase_token_")
        or id_token.startswith("mock_supabase_")
    ):
        clean_prefix = (
            "mock_supabase_token_"
            if id_token.startswith("mock_supabase_token_")
            else ("mock_supabase_" if id_token.startswith("mock_supabase_") else "mock_token_")
        )
        parts = id_token.split(":")
        uid = parts[0].replace(clean_prefix, "")
        email = parts[1] if len(parts) > 1 else f"{uid}@example.com"
        name = parts[2] if len(parts) > 2 else "Test User"
        return {
            "uid": uid,
            "email": email,
            "name": name,
            "picture": "",
            "email_verified": True,
        }

    # Resolve configured Firebase project ID (fail closed if missing/empty)
    if "FIREBASE_PROJECT_ID" in os.environ:
        project_id = (os.environ.get("FIREBASE_PROJECT_ID") or "").strip()
    else:
        project_id = (getattr(config, "FIREBASE_PROJECT_ID", "") or "").strip()

    if not project_id:
        return None

    # Verify live token with Google's public tokeninfo service
    try:
        url = f"https://oauth2.googleapis.com/tokeninfo?id_token={urllib.parse.quote(id_token)}"
        req = urllib.request.Request(url, headers={"User-Agent": "LagosUpdatesDirectory/1.0"})
        with urllib.request.urlopen(req, timeout=8) as response:
            if response.status != 200:
                return None
            payload = json.loads(response.read().decode("utf-8"))
            if not isinstance(payload, dict):
                return None

            raw_uid = payload.get("sub") or payload.get("user_id") or ""
            uid = raw_uid.strip() if isinstance(raw_uid, str) else str(raw_uid).strip()
            if not uid:
                return None

            # Strict audience and issuer checks against Firebase project ID
            if payload.get("aud") != project_id:
                return None
            if payload.get("iss") != f"https://securetoken.google.com/{project_id}":
                return None

            # Strict expiration check
            try:
                exp_ts = int(payload.get("exp"))
            except (TypeError, ValueError):
                return None
            if exp_ts <= int(time.time()):
                return None

            # Require verified, non-empty email
            ev = payload.get("email_verified")
            if not (ev is True or (isinstance(ev, str) and ev.strip().lower() == "true")):
                return None
            raw_email = payload.get("email") or ""
            email = raw_email.strip() if isinstance(raw_email, str) else ""
            if not email:
                return None

            return {
                "uid": uid,
                "email": email,
                "name": payload.get("name", ""),
                "picture": payload.get("picture", ""),
                "email_verified": True,
            }
    except Exception as e:
        print("[Firebase Auth] Token verification failed:", e)
        return None
