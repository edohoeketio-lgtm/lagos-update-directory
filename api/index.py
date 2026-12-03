import os
import sys
import urllib.parse

# Ensure project root is in sys.path
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from server.app import DirectoryAppHandler
from server.db import init_db

_INIT_ERROR = None

if os.environ.get("VERCEL") and not os.environ.get("SUPABASE_KEY"):
    print(
        "[Vercel Adapter] Warning: Running on Vercel without SUPABASE_KEY; "
        "SQLite (/tmp/directory.db) and uploads (/tmp/uploads) are ephemeral per instance.",
        file=sys.stderr,
    )

# Initialize database on cold start
try:
    init_db()
except Exception as e:
    _INIT_ERROR = str(e)
    print(f"[Vercel Adapter] Error initializing DB: {e}", file=sys.stderr)


class handler(DirectoryAppHandler):
    def _restore_vercel_api_path(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path not in ("/api", "/api/index"):
            return
        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        raw_targets = qs.pop("__path", None)
        if not raw_targets:
            return
        target = urllib.parse.unquote(raw_targets[0] or "").strip()
        if (
            not target.startswith("/api/")
            or "\\" in target
            or "\x00" in target
            or ".." in target.split("/")
        ):
            return
        rem_query = urllib.parse.urlencode(qs, doseq=True)
        self.path = f"{target}?{rem_query}" if rem_query else target

    def _check_init_ok(self) -> bool:
        if _INIT_ERROR is not None:
            self.send_json(500, {"error": "Database initialization error."})
            return False
        return True

    def do_GET(self):
        self._restore_vercel_api_path()
        if not self._check_init_ok():
            return
        return super().do_GET()

    def do_POST(self):
        self._restore_vercel_api_path()
        if not self._check_init_ok():
            return
        return super().do_POST()

    def do_HEAD(self):
        self._restore_vercel_api_path()
        if not self._check_init_ok():
            return
        return super().do_HEAD()

    def do_OPTIONS(self):
        self._restore_vercel_api_path()
        return super().do_OPTIONS()
