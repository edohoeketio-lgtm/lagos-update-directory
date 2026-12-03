"""
Isolated Opaque-Box E2E Test Harness for Lagos Updates Directory.

Uses Python 3.12 stdlib only (no external packages).
Strictly avoids importing ``server.*`` or ``passenger_wsgi`` at module import time;
environment isolation and ordered module reloading occur inside
``LagosTestEnvironment.start()`` before any database or HTTP handler runs.
"""
from __future__ import annotations

import base64
import http.client
import http.server
import importlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote

REPO_ROOT = Path(__file__).resolve().parents[2]
REAL_DB_PATH = (REPO_ROOT / "data" / "directory.db").resolve()
REAL_UPLOAD_DIR = (REPO_ROOT / "data" / "uploads").resolve()

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


# 1x1 valid RGBA PNG bytes
_VALID_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4"
    b"\x00\x00\x00\x0bIDATx\x9cc`\x00\x02\x00\x00\x05\x00\x01\x0d\n-\xb4"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)

# Minimal valid JPEG magic-byte header + EOI
_VALID_JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"

# Minimal valid WebP RIFF/WEBP header
_VALID_WEBP_BYTES = b"RIFF\x18\x00\x00\x00WEBPVP8 \x0c\x00\x00\x00\x30\x01\x00\x9d\x01\x2a\x01\x00\x01\x00\x00\x00"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


@dataclass
class HttpResponse:
    """Normalized HTTP / WSGI response wrapper for opaque-box assertions."""

    status: int
    reason: str
    headers: dict[str, str]
    raw_headers: list[tuple[str, str]]
    body: bytes

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    @property
    def data(self) -> Any:
        try:
            return json.loads(self.text)
        except Exception:
            return None

    def header(self, name: str, default: str = "") -> str:
        return self.headers.get(name.lower(), default)


class HttpClient:
    """Raw TCP HTTP client using ``http.client.HTTPConnection`` (preserves unnormalized paths)."""

    def __init__(self, host: str, port: int, timeout: float = 10.0):
        self.host = host
        self.port = port
        self.timeout = timeout

    def request(
        self,
        method: str,
        path: str,
        json_body: Any = None,
        body: bytes | str | None = None,
        headers: dict[str, str] | None = None,
    ) -> HttpResponse:
        req_headers = dict(headers or {})
        payload: bytes | None = None
        if json_body is not None:
            payload = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
        elif body is not None:
            payload = body.encode("utf-8") if isinstance(body, str) else body

        if payload is not None and "Content-Length" not in {k.title(): v for k, v in req_headers.items()}:
            req_headers["Content-Length"] = str(len(payload))

        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            conn.request(method.upper(), path, body=payload, headers=req_headers)
            resp = conn.getresponse()
            raw_body = resp.read()
            raw_headers = resp.getheaders()
            norm_headers = {k.lower(): v for k, v in raw_headers}
            return HttpResponse(
                status=resp.status,
                reason=resp.reason,
                headers=norm_headers,
                raw_headers=raw_headers,
                body=raw_body,
            )
        except http.client.RemoteDisconnected as exc:
            return HttpResponse(
                status=500,
                reason=f"RemoteDisconnected: {exc}",
                headers={},
                raw_headers=[],
                body=b"",
            )
        finally:
            conn.close()

    def get(self, path: str, headers: dict[str, str] | None = None) -> HttpResponse:
        return self.request("GET", path, headers=headers)

    def post(
        self,
        path: str,
        json_body: Any = None,
        body: bytes | str | None = None,
        headers: dict[str, str] | None = None,
    ) -> HttpResponse:
        return self.request("POST", path, json_body=json_body, body=body, headers=headers)

    def head(self, path: str, headers: dict[str, str] | None = None) -> HttpResponse:
        return self.request("HEAD", path, headers=headers)

    def options(self, path: str, headers: dict[str, str] | None = None) -> HttpResponse:
        return self.request("OPTIONS", path, headers=headers)


class WsgiClient:
    """PEP 3333 WSGI test client wrapping ``passenger_wsgi.application``."""

    def __init__(self, app):
        self.app = app

    def request(
        self,
        method: str,
        path: str,
        script_name: str = "/directory",
        json_body: Any = None,
        body: bytes | str | None = None,
        headers: dict[str, str] | None = None,
        remote_addr: str = "127.0.0.1",
    ) -> HttpResponse:
        if "?" in path:
            raw_path, query_string = path.split("?", 1)
        else:
            raw_path, query_string = path, ""

        req_headers = dict(headers or {})
        payload = b""
        if json_body is not None:
            payload = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
        elif body is not None:
            payload = body.encode("utf-8") if isinstance(body, str) else body

        environ: dict[str, Any] = {
            "REQUEST_METHOD": method.upper(),
            "SCRIPT_NAME": script_name,
            "PATH_INFO": unquote(raw_path),
            "QUERY_STRING": query_string,
            "SERVER_NAME": "127.0.0.1",
            "SERVER_PORT": "80",
            "SERVER_PROTOCOL": "HTTP/1.1",
            "REMOTE_ADDR": remote_addr,
            "wsgi.version": (1, 0),
            "wsgi.url_scheme": "http",
            "wsgi.input": io.BytesIO(payload),
            "wsgi.errors": io.StringIO(),
            "wsgi.multithread": True,
            "wsgi.multiprocess": False,
            "wsgi.run_once": False,
        }

        if payload:
            environ["CONTENT_LENGTH"] = str(len(payload))

        for k, v in req_headers.items():
            kl = k.lower()
            if kl == "content-type":
                environ["CONTENT_TYPE"] = v
            elif kl == "content-length":
                environ["CONTENT_LENGTH"] = v
            else:
                environ["HTTP_" + kl.upper().replace("-", "_")] = v

        captured_status: list[str] = ["500 Internal Server Error"]
        captured_headers: list[tuple[str, str]] = []

        def start_response(status_str: str, resp_headers: list[tuple[str, str]], exc_info=None):
            captured_status[0] = status_str
            captured_headers.clear()
            captured_headers.extend(resp_headers)

        chunks = list(self.app(environ, start_response))
        resp_body = b"".join(chunks)
        status_parts = captured_status[0].split(" ", 1)
        status_code = int(status_parts[0])
        reason = status_parts[1] if len(status_parts) > 1 else ""
        norm_headers = {k.lower(): v for k, v in captured_headers}

        return HttpResponse(
            status=status_code,
            reason=reason,
            headers=norm_headers,
            raw_headers=list(captured_headers),
            body=resp_body,
        )

    def get(self, path: str, script_name: str = "/directory", headers: dict[str, str] | None = None) -> HttpResponse:
        return self.request("GET", path, script_name=script_name, headers=headers)

    def post(
        self,
        path: str,
        script_name: str = "/directory",
        json_body: Any = None,
        body: bytes | str | None = None,
        headers: dict[str, str] | None = None,
    ) -> HttpResponse:
        return self.request("POST", path, script_name=script_name, json_body=json_body, body=body, headers=headers)

    def head(self, path: str, script_name: str = "/directory", headers: dict[str, str] | None = None) -> HttpResponse:
        return self.request("HEAD", path, script_name=script_name, headers=headers)


class _QuietThreadingHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class LagosTestEnvironment:
    """
    Fully isolated temporary DB, upload directory, email log, and live
    ThreadingHTTPServer + passenger_wsgi WSGI client.
    """

    _active_instance: "LagosTestEnvironment | None" = None

    def __init__(
        self,
        test_mode: str | None = "1",
        admin_passkey: str = "test-admin-passkey-2026",
        flw_secret_hash: str = "test-flw-webhook-hash",
        flw_secret_key: str = "FLWSECK_TEST-mock",
        flw_public_key: str = "FLWPUBK_TEST-mock",
        flw_base_url: str = "https://api.flutterwave.com/v3",
        firebase_project_id: str = "lagos-updates-test",
        supabase_key: str = "",
        app_base_url: str | None = None,
    ):
        self.test_mode = test_mode
        self.admin_passkey = admin_passkey
        self.flw_secret_hash = flw_secret_hash
        self.flw_secret_key = flw_secret_key
        self.flw_public_key = flw_public_key
        self.flw_base_url = flw_base_url
        self.firebase_project_id = firebase_project_id
        self.supabase_key = supabase_key
        self.app_base_url = app_base_url

        self.temp_dir: Path | None = None
        self.db_path: Path | None = None
        self.upload_dir: Path | None = None
        self.log_path: Path | None = None
        self._orig_env: dict[str, str] | None = None

        self.httpd: _QuietThreadingHTTPServer | None = None
        self.server_thread: threading.Thread | None = None
        self.port: int = 0
        self.base_url: str = ""
        self.http: HttpClient | None = None
        self.wsgi: WsgiClient | None = None
        self._modules: dict[str, Any] = {}

    def __enter__(self) -> "LagosTestEnvironment":
        return self.start()

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.stop()

    @staticmethod
    def _load_or_reload(name: str):
        if name in sys.modules:
            return importlib.reload(sys.modules[name])
        return importlib.import_module(name)

    def reset_rate_limiters(self) -> None:
        rl_mod = self._modules.get("rate_limiter")
        if rl_mod is not None:
            for attr_name in dir(rl_mod):
                obj = getattr(rl_mod, attr_name, None)
                if hasattr(obj, "requests") and isinstance(obj.requests, dict):
                    obj.requests.clear()
        app_mod = self._modules.get("app")
        if app_mod is not None:
            for attr_name in dir(app_mod):
                obj = getattr(app_mod, attr_name, None)
                if hasattr(obj, "requests") and isinstance(obj.requests, dict):
                    obj.requests.clear()

    def start(self) -> "LagosTestEnvironment":
        if LagosTestEnvironment._active_instance is not None:
            raise RuntimeError("Nested LagosTestEnvironment is not allowed")

        LagosTestEnvironment._active_instance = self
        try:
            self._orig_env = os.environ.copy()

            self.temp_dir = Path(tempfile.mkdtemp(prefix="lagos_e2e_"))
            self.db_path = self.temp_dir / "directory.db"
            self.upload_dir = self.temp_dir / "uploads"
            self.upload_dir.mkdir(parents=True, exist_ok=True)
            self.log_path = self.temp_dir / "email_log.txt"

            if self.test_mode is None:
                os.environ["LAGOS_TEST_MODE"] = "0"
            else:
                os.environ["LAGOS_TEST_MODE"] = str(self.test_mode)

            os.environ["DB_PATH"] = str(self.db_path)
            os.environ["UPLOAD_DIR"] = str(self.upload_dir)
            os.environ["LOG_PATH"] = str(self.log_path)
            os.environ["ADMIN_PASSKEY"] = self.admin_passkey
            os.environ["ADMIN_PASSWORD"] = self.admin_passkey
            os.environ["FLW_SECRET_HASH"] = self.flw_secret_hash
            os.environ["FLW_SECRET_KEY"] = self.flw_secret_key
            os.environ["FLW_PUBLIC_KEY"] = self.flw_public_key
            os.environ["FLW_BASE_URL"] = self.flw_base_url
            os.environ["FIREBASE_PROJECT_ID"] = self.firebase_project_id
            os.environ["SUPABASE_KEY"] = self.supabase_key
            os.environ["APP_BASE_URL"] = self.app_base_url or "http://127.0.0.1:0"

            # Prevent .env load_env_file() setdefault() from injecting live provider keys or altering rate limits
            os.environ["RESEND_API_KEY"] = ""
            os.environ["MAILGUN_API_KEY"] = ""
            os.environ["MAILGUN_DOMAIN"] = ""
            os.environ["SMTP_HOST"] = ""
            os.environ["SMTP_USER"] = ""
            os.environ["SMTP_PASS"] = ""
            os.environ["POSTHOG_API_KEY"] = ""
            os.environ["RATE_LIMIT_SUBMISSIONS_PER_HOUR"] = "10"

            order = [
                "server.config",
                "server.rate_limiter",
                "server.firebase_auth",
                "server.supabase_db",
                "server.validators",
                "server.flutterwave",
                "server.email_service",
                "server.db",
                "server.app",
            ]
            for mod_name in order:
                short = mod_name.split(".", 1)[1]
                self._modules[short] = self._load_or_reload(mod_name)

            cfg = self._modules["config"]
            db_mod = self._modules["db"]
            val_mod = self._modules["validators"]
            email_mod = self._modules["email_service"]
            flw_mod = self._modules["flutterwave"]
            fb_mod = self._modules["firebase_auth"]
            app_mod = self._modules["app"]

            # Explicitly patch module-level copied attributes so no fallback leaks in
            cfg.LAGOS_TEST_MODE = os.environ.get("LAGOS_TEST_MODE", "").strip() == "1"
            cfg.DB_PATH = str(self.db_path)
            cfg.ADMIN_PASSKEY = self.admin_passkey
            cfg.FLW_SECRET_HASH = self.flw_secret_hash
            cfg.FLW_SECRET_KEY = self.flw_secret_key
            cfg.FLW_PUBLIC_KEY = self.flw_public_key
            cfg.FLW_BASE_URL = self.flw_base_url
            cfg.FIREBASE_PROJECT_ID = self.firebase_project_id
            cfg.SUPABASE_KEY = self.supabase_key
            cfg.RESEND_API_KEY = ""
            cfg.MAILGUN_API_KEY = ""
            cfg.MAILGUN_DOMAIN = ""
            cfg.SMTP_HOST = ""
            cfg.SMTP_USER = ""
            cfg.SMTP_PASS = ""
            cfg.POSTHOG_API_KEY = ""
            cfg.RATE_LIMIT_SUBMISSIONS_PER_HOUR = 10

            db_mod.DB_PATH = str(self.db_path)
            val_mod.UPLOAD_DIR = str(self.upload_dir)
            val_mod.SUPABASE_KEY = self.supabase_key

            email_mod.LOG_PATH = str(self.log_path)
            email_mod.RESEND_API_KEY = ""
            email_mod.MAILGUN_API_KEY = ""
            email_mod.MAILGUN_DOMAIN = ""
            email_mod.SMTP_HOST = ""
            email_mod.SMTP_USER = ""
            email_mod.SMTP_PASS = ""

            flw_mod.FLW_SECRET_KEY = self.flw_secret_key
            flw_mod.FLW_PUBLIC_KEY = self.flw_public_key
            flw_mod.FLW_BASE_URL = self.flw_base_url
            fb_mod.FIREBASE_PROJECT_ID = self.firebase_project_id

            app_mod.ADMIN_PASSKEY = self.admin_passkey
            app_mod.FLW_SECRET_HASH = self.flw_secret_hash
            app_mod.FLW_SECRET_KEY = self.flw_secret_key
            app_mod.FLW_PUBLIC_KEY = self.flw_public_key
            app_mod.FIREBASE_PROJECT_ID = self.firebase_project_id
            app_mod.POSTHOG_API_KEY = ""

            # Safety guard: NEVER touch production DB or uploads directory
            assert Path(db_mod.DB_PATH).resolve() != REAL_DB_PATH, "DB isolation failed!"
            assert Path(val_mod.UPLOAD_DIR).resolve() != REAL_UPLOAD_DIR, "UPLOAD_DIR isolation failed!"

            self.reset_rate_limiters()
            db_mod.init_db()

            handler_cls = app_mod.DirectoryAppHandler
            self.httpd = _QuietThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
            self.port = self.httpd.server_address[1]
            self.base_url = f"http://127.0.0.1:{self.port}"

            resolved_base = (self.app_base_url or self.base_url).rstrip("/")
            os.environ["APP_BASE_URL"] = resolved_base
            if hasattr(cfg, "APP_BASE_URL"):
                cfg.APP_BASE_URL = resolved_base
            if hasattr(email_mod, "APP_BASE_URL"):
                email_mod.APP_BASE_URL = resolved_base

            self.server_thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
            self.server_thread.start()

            self.http = HttpClient("127.0.0.1", self.port)

            # Wait for health check
            deadline = time.time() + 5.0
            while time.time() < deadline:
                try:
                    res = self.http.get("/api/health")
                    if res.status == 200:
                        break
                except Exception:
                    time.sleep(0.02)

            # Import/reload passenger_wsgi ONLY AFTER DB_PATH isolation is established
            wsgi_mod = self._load_or_reload("passenger_wsgi")
            self._modules["passenger_wsgi"] = wsgi_mod
            self.wsgi = WsgiClient(wsgi_mod.application)
            return self
        except Exception:
            self.stop()
            raise

    def stop(self) -> None:
        try:
            if self.httpd is not None:
                try:
                    self.httpd.shutdown()
                except Exception:
                    pass
                try:
                    self.httpd.server_close()
                except Exception:
                    pass
                self.httpd = None

            if self.server_thread is not None:
                self.server_thread.join(timeout=5.0)
                self.server_thread = None

            if self.temp_dir is not None:
                shutil.rmtree(self.temp_dir, ignore_errors=True)
                self.temp_dir = None

            if self._orig_env is not None:
                os.environ.clear()
                os.environ.update(self._orig_env)
                self._orig_env = None
        finally:
            if LagosTestEnvironment._active_instance is self:
                LagosTestEnvironment._active_instance = None

    # ------------------------------------------------------------------
    # Opaque-box Helpers (HTTP/WSGI/Auth/Payloads/Logs only)
    # ------------------------------------------------------------------

    @staticmethod
    def create_valid_png_b64() -> str:
        return "data:image/png;base64," + base64.b64encode(_VALID_PNG_BYTES).decode("ascii")

    @staticmethod
    def create_valid_jpeg_b64() -> str:
        return "data:image/jpeg;base64," + base64.b64encode(_VALID_JPEG_BYTES).decode("ascii")

    @staticmethod
    def create_valid_webp_b64() -> str:
        return "data:image/webp;base64," + base64.b64encode(_VALID_WEBP_BYTES).decode("ascii")

    def admin_headers(self) -> dict[str, str]:
        return {"X-Admin-Key": self.admin_passkey}

    def webhook_headers(self, secret: str | None = None) -> dict[str, str]:
        return {"verif-hash": self.flw_secret_hash if secret is None else secret}

    @staticmethod
    def vendor_headers(token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"}

    @staticmethod
    def mock_firebase_token(
        uid: str = "uid_e2e_1",
        email: str = "visitor1@lagos.ng",
        name: str = "Lagos Visitor",
    ) -> str:
        return f"mock_token_{uid}:{email}:{name}"

    @staticmethod
    def mock_supabase_jwt(
        sub: str = "sb_uid_e2e_1",
        email: str = "sbuser1@lagos.ng",
        name: str = "Supabase Visitor",
        aud: str = "authenticated",
        role: str = "authenticated",
        iss: str = "https://wpfyfommvhopjvwdzjsf.supabase.co/auth/v1",
        exp_offset: int = 3600,
    ) -> str:
        header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode("utf-8"))
        payload = _b64url(
            json.dumps(
                {
                    "sub": sub,
                    "email": email,
                    "aud": aud,
                    "role": role,
                    "iss": iss,
                    "exp": int(time.time()) + exp_offset,
                    "user_metadata": {"full_name": name},
                }
            ).encode("utf-8")
        )
        return f"{header}.{payload}.mock_signature"

    def register_vendor(
        self,
        email: str = "vendor1@lagos.ng",
        password: str = "StrongPass123!",
        business_name: str = "Eko Prime Bistro",
        whatsapp: str = "08031234567",
        rc_number: str = "RC 1849201",
    ) -> tuple[str, dict[str, Any], HttpResponse]:
        assert self.http is not None
        resp = self.http.post(
            "/api/vendor/register",
            json_body={
                "email": email,
                "password": password,
                "business_name": business_name,
                "whatsapp": whatsapp,
                "rc_number": rc_number,
            },
        )
        data = resp.data or {}
        return data.get("token", ""), data.get("vendor", {}), resp

    def login_vendor(self, email: str, password: str) -> tuple[str, dict[str, Any], HttpResponse]:
        assert self.http is not None
        resp = self.http.post(
            "/api/vendor/login",
            json_body={"email": email, "password": password},
        )
        data = resp.data or {}
        return data.get("token", ""), data.get("vendor", {}), resp

    def create_submission_payload(self, **overrides: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "business_name": "Eko Prime Bistro",
            "rc_number": "RC 1849201",
            "category": "restaurant",
            "area": "Victoria Island",
            "description": "Authentic Lagos culinary experience and private dining in Victoria Island.",
            "price_range": "₦25,000 - ₦60,000",
            "whatsapp": "08031234567",
            "instagram": "@ekoprimebistro",
            "plan_tier": "verified",
            "contact_name": "Tunde Adeyemi",
            "contact_email": "vendor1@lagos.ng",
            "photos": [],
        }
        payload.update(overrides)
        return payload

    def create_payment_intent_and_verify(
        self,
        token: str,
        payment_type: str,
        target_id: str,
        duration: str | None = None,
        tx_id_prefix: str = "mock_tx_",
        customer: dict[str, Any] | None = None,
    ) -> tuple[HttpResponse, HttpResponse]:
        assert self.http is not None
        intent_body: dict[str, Any] = {
            "payment_type": payment_type,
            "target_id": target_id,
        }
        if duration is not None:
            intent_body["duration"] = duration

        intent_resp = self.http.post(
            "/api/payments/intent",
            json_body=intent_body,
            headers=self.vendor_headers(token),
        )
        intent_data = intent_resp.data or {}
        tx_ref = intent_data.get("tx_ref") or f"LU-FALLBACK-{int(time.time() * 1000)}"
        amount = intent_data.get("amount")
        metadata = intent_data.get("metadata") or ({"duration": duration} if duration else {})

        verify_body: dict[str, Any] = {
            "transaction_id": f"{tx_id_prefix}{target_id}_{int(time.time() * 1000)}",
            "tx_ref": tx_ref,
            "payment_type": payment_type,
            "target_id": target_id,
            "customer": customer or {"email": "vendor1@lagos.ng", "name": "Tunde Adeyemi", "phone": "+2348031234567"},
            "metadata": metadata,
        }
        if amount is not None:
            verify_body["expected_amount"] = amount

        verify_resp = self.http.post(
            "/api/payments/verify",
            json_body=verify_body,
            headers=self.vendor_headers(token),
        )
        return intent_resp, verify_resp

    def read_email_log(self) -> str:
        if self.log_path and self.log_path.is_file():
            return self.log_path.read_text(encoding="utf-8", errors="replace")
        return ""

    @staticmethod
    def read_repo_file(rel_path: str) -> str:
        return (REPO_ROOT / rel_path).read_text(encoding="utf-8", errors="replace")
