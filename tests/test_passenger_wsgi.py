"""
Comprehensive PEP 3333 & Subpath WSGI Tests for passenger_wsgi.py (Item 17).
Isolates DB_PATH, UPLOAD_DIR, and rate limiters so tests never touch production state.
"""
import io
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch
from wsgiref.validate import validator

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import passenger_wsgi
from server import config, db as db_mod, email_service as email_mod, validators as val_mod
from server.app import admin_limiter
from server.rate_limiter import limiter


def _call_wsgi(
    method: str,
    path_info: str,
    script_name: str = "",
    query_string: str = "",
    headers: dict | None = None,
    body: bytes = b"",
    remote_addr: str = "127.0.0.1",
    request_uri: str | None = None,
    validate_pep3333: bool = False,
):
    environ = {
        "REQUEST_METHOD": method.upper(),
        "SCRIPT_NAME": script_name,
        "PATH_INFO": path_info,
        "QUERY_STRING": query_string,
        "SERVER_NAME": "127.0.0.1",
        "SERVER_PORT": "80",
        "SERVER_PROTOCOL": "HTTP/1.1",
        "REMOTE_ADDR": remote_addr,
        "wsgi.version": (1, 0),
        "wsgi.url_scheme": "http",
        "wsgi.input": io.BytesIO(body),
        "wsgi.errors": io.StringIO(),
        "wsgi.multithread": True,
        "wsgi.multiprocess": False,
        "wsgi.run_once": False,
    }
    if request_uri is not None:
        environ["REQUEST_URI"] = request_uri
    if body:
        environ["CONTENT_LENGTH"] = str(len(body))
    for k, v in (headers or {}).items():
        kl = k.lower()
        if kl == "content-type":
            environ["CONTENT_TYPE"] = v
        elif kl == "content-length":
            environ["CONTENT_LENGTH"] = v
        else:
            environ["HTTP_" + kl.upper().replace("-", "_")] = v

    captured = {"status": "", "headers": []}

    def start_response(status_str, resp_headers, exc_info=None):
        captured["status"] = status_str
        captured["headers"] = list(resp_headers)

    app = validator(passenger_wsgi.application) if validate_pep3333 else passenger_wsgi.application
    res_iter = app(environ, start_response)
    try:
        chunks = list(res_iter)
    finally:
        if hasattr(res_iter, "close"):
            res_iter.close()
    resp_body = b"".join(chunks)
    code = int(captured["status"].split(" ", 1)[0])
    hdr_map = {k.lower(): v for k, v in captured["headers"]}
    return code, captured["headers"], hdr_map, resp_body


class TestPassengerWSGI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp_dir = tempfile.TemporaryDirectory()
        cls.temp_db_path = os.path.join(cls._tmp_dir.name, "wsgi_test.db")
        cls.temp_upload_dir = os.path.join(cls._tmp_dir.name, "uploads")
        cls.temp_email_log = os.path.join(cls._tmp_dir.name, "email_log.txt")
        os.makedirs(cls.temp_upload_dir, exist_ok=True)

        cls._patches = [
            patch.object(db_mod, "DB_PATH", cls.temp_db_path),
            patch.object(config, "DB_PATH", cls.temp_db_path),
            patch.object(val_mod, "UPLOAD_DIR", cls.temp_upload_dir),
            patch.object(email_mod, "LOG_PATH", cls.temp_email_log),
            patch.object(db_mod, "is_supabase_enabled", return_value=False),
            patch.object(config, "ADMIN_PASSKEY", "wsgi-test-admin-key"),
            patch.dict(os.environ, {"LAGOS_TEST_MODE": "1", "TRUSTED_PROXIES": "", "LOG_PATH": cls.temp_email_log}),
        ]
        for p in cls._patches:
            p.start()
        limiter.clear()
        admin_limiter.clear()
        db_mod.init_db()

    @classmethod
    def tearDownClass(cls):
        limiter.clear()
        admin_limiter.clear()
        for p in reversed(cls._patches):
            p.stop()
        cls._tmp_dir.cleanup()

    def setUp(self):
        limiter.clear()
        admin_limiter.clear()

    def test_root_mount_serves_index_and_api_health(self):
        code, _, hdrs, body = _call_wsgi("GET", "/", script_name="", validate_pep3333=True)
        self.assertEqual(code, 200)
        self.assertIn("text/html", hdrs.get("content-type", "").lower())
        self.assertIn(b"Lagos Updates", body)
        self.assertNotIn(b"window.__APP_BASE__", body)
        self.assertEqual(hdrs.get("x-content-type-options", "").lower(), "nosniff")
        self.assertEqual(hdrs.get("x-frame-options", "").upper(), "SAMEORIGIN")

        code_api, _, hdrs_api, body_api = _call_wsgi("GET", "/api/health", script_name="", validate_pep3333=True)
        self.assertEqual(code_api, 200)
        self.assertEqual(json.loads(body_api.decode("utf-8"))["status"], "ok")

    def test_subpath_directory_directory_serves_directory_page_not_index(self):
        # 1. Unstripped PATH_INFO="/directory/directory"
        code1, _, _, body1 = _call_wsgi("GET", "/directory/directory", script_name="/directory")
        self.assertEqual(code1, 200)
        self.assertIn(b'id="listings-grid"', body1)

        # 2. Standard PEP 3333 stripped PATH_INFO="/directory" with REQUEST_URI="/directory/directory"
        code2, _, _, body2 = _call_wsgi(
            "GET",
            "/directory",
            script_name="/directory",
            request_uri="/directory/directory",
        )
        self.assertEqual(code2, 200)
        self.assertIn(b'id="listings-grid"', body2)

        # 3. /directory/directory.html
        code3, _, _, body3 = _call_wsgi("GET", "/directory/directory.html", script_name="/directory")
        self.assertEqual(code3, 200)
        self.assertIn(b'id="listings-grid"', body3)

    def test_subpath_mount_root_without_trailing_slash_redirects_301_preserving_query(self):
        # 1. PEP 3333 PATH_INFO="" with validator enabled
        code1, _, hdrs1, body1 = _call_wsgi(
            "GET",
            "",
            script_name="/directory",
            query_string="action=list_business",
            validate_pep3333=True,
        )
        self.assertEqual(code1, 301)
        self.assertEqual(hdrs1.get("location"), "/directory/?action=list_business")
        self.assertIn("text/plain", hdrs1.get("content-type", "").lower())
        self.assertEqual(hdrs1.get("x-content-type-options", "").lower(), "nosniff")
        self.assertEqual(body1, b"")

        # 1b. GET /directory?x=1 through wsgiref.validate.validator
        code1b, _, hdrs1b, body1b = _call_wsgi(
            "GET",
            "",
            script_name="/directory",
            query_string="x=1",
            validate_pep3333=True,
        )
        self.assertEqual(code1b, 301)
        self.assertEqual(hdrs1b.get("location"), "/directory/?x=1")
        self.assertIn("text/plain", hdrs1b.get("content-type", "").lower())
        self.assertEqual(body1b, b"")

        # 2. Unstripped PATH_INFO == script_name with REQUEST_URI == "/directory"
        code2, _, hdrs2, _ = _call_wsgi(
            "GET",
            "/directory",
            script_name="/directory",
            query_string="tab=featured",
            request_uri="/directory",
            validate_pep3333=True,
        )
        self.assertEqual(code2, 301)
        self.assertEqual(hdrs2.get("location"), "/directory/?tab=featured")
        self.assertIn("text/plain", hdrs2.get("content-type", "").lower())

        # 3. HEAD mount root redirect also returns 301 with PEP 3333 validator
        code3, _, hdrs3, body3 = _call_wsgi("HEAD", "", script_name="/directory", validate_pep3333=True)
        self.assertEqual(code3, 301)
        self.assertEqual(hdrs3.get("location"), "/directory/")
        self.assertIn("text/plain", hdrs3.get("content-type", "").lower())
        self.assertEqual(body3, b"")

    def test_pep3333_validation_and_hop_by_hop_header_stripping(self):
        hop_names = {
            "connection",
            "keep-alive",
            "proxy-authenticate",
            "proxy-authorization",
            "te",
            "trailers",
            "transfer-encoding",
            "upgrade",
        }
        for method, path in (
            ("GET", "/directory/"),
            ("GET", "/directory/api/health"),
            ("HEAD", "/directory/api/health"),
            ("HEAD", "/directory/"),
            ("GET", "/directory/api/does-not-exist"),
        ):
            code, raw_headers, _, body = _call_wsgi(method, path, script_name="/directory", validate_pep3333=True)
            lower_names = {k.lower() for k, _ in raw_headers}
            self.assertFalse(hop_names & lower_names, f"Hop-by-hop headers leaked on {method} {path}: {raw_headers}")
            if method == "HEAD":
                self.assertEqual(body, b"")
                self.assertIn(code, (200, 404))

    def test_head_security_and_api_routing(self):
        # HEAD /api/health returns 200 JSON headers and empty body
        code_ok, _, hdrs_ok, body_ok = _call_wsgi("HEAD", "/directory/api/health", script_name="/directory")
        self.assertEqual(code_ok, 200)
        self.assertIn("application/json", hdrs_ok.get("content-type", "").lower())
        self.assertEqual(body_ok, b"")

        # HEAD /.env MUST NOT bypass static blocklist
        code_env, _, _, body_env = _call_wsgi("HEAD", "/.env", script_name="")
        self.assertEqual(code_env, 403)
        self.assertEqual(body_env, b"")

        code_sub_env, _, _, body_sub_env = _call_wsgi("HEAD", "/directory/.env", script_name="/directory")
        self.assertEqual(code_sub_env, 403)
        self.assertEqual(body_sub_env, b"")

    def test_script_name_xss_validation_and_escaping(self):
        for bad_script in (
            '/directory"><script>alert(1)</script>',
            '/directory";alert(1);//',
            "/directory/../secret",
            "/.",
            "/directory/.",
            "/dir with spaces",
        ):
            self.assertEqual(passenger_wsgi._sanitize_script_name(bad_script), "")
            code, _, _, body = _call_wsgi("GET", "/", script_name=bad_script)
            self.assertEqual(code, 200)
            text = body.decode("utf-8", errors="replace")
            self.assertNotIn("<script>alert(1)</script>", text)
            self.assertNotIn('";alert(1);//', text)
            self.assertNotIn("window.__APP_BASE__", text)

    def test_x_forwarded_for_spoofing_blocked_unless_trusted_proxy(self):
        # Exhaust admin_limiter from untrusted REMOTE_ADDR while rotating X-Forwarded-For
        for i in range(12):
            code, _, _, _ = _call_wsgi(
                "GET",
                "/api/admin/metrics",
                headers={"X-Admin-Key": "wrong-key", "X-Forwarded-For": f"198.51.100.{i + 10}"},
                remote_addr="203.0.113.5",
            )
            if i < 10:
                self.assertEqual(code, 401)
            else:
                self.assertEqual(code, 429, "Spoofed X-Forwarded-For bypassed admin rate limit!")

        admin_limiter.clear()

        # When REMOTE_ADDR IS a trusted proxy, rightmost non-trusted X-Forwarded-For IP is used
        with patch.dict(os.environ, {"TRUSTED_PROXIES": "10.0.0.1"}):
            for i in range(10):
                code, _, _, _ = _call_wsgi(
                    "GET",
                    "/api/admin/metrics",
                    headers={"X-Admin-Key": "wrong-key", "X-Forwarded-For": "1.2.3.4, 198.51.100.77, 10.0.0.1"},
                    remote_addr="10.0.0.1",
                )
                self.assertEqual(code, 401)
            # Same client IP via trusted proxy is now locked out (429)
            code_locked, _, _, _ = _call_wsgi(
                "GET",
                "/api/admin/metrics",
                headers={"X-Admin-Key": "wrong-key", "X-Forwarded-For": "9.9.9.9, 198.51.100.77"},
                remote_addr="10.0.0.1",
            )
            self.assertEqual(code_locked, 429)
            # Different client IP via trusted proxy is not locked out (401)
            code_other, _, _, _ = _call_wsgi(
                "GET",
                "/api/admin/metrics",
                headers={"X-Admin-Key": "wrong-key", "X-Forwarded-For": "198.51.100.88"},
                remote_addr="10.0.0.1",
            )
            self.assertEqual(code_other, 401)

    def test_subpath_rewriting_html_json_css_and_no_double_prefix(self):
        # 1. HTML rewriting (shim, meta app-base, img, vendor.html root-relative links)
        code, _, hdrs, body = _call_wsgi("GET", "/directory/", script_name="/directory")
        self.assertEqual(code, 200)
        html_text = body.decode("utf-8")
        self.assertIn('<base href="/directory/">', html_text)
        self.assertIn('window.__APP_BASE__=B', html_text)
        self.assertIn('var B="/directory";', html_text)
        self.assertIn('<meta name="app-base" content="/directory">', html_text)
        self.assertIn("/directory/img/", html_text)
        self.assertNotIn("/directory/directory/img/", html_text)

        code_v, _, _, body_v = _call_wsgi("GET", "/directory/vendor.html", script_name="/directory")
        self.assertEqual(code_v, 200)
        vendor_text = body_v.decode("utf-8")
        self.assertIn('href="/directory/directory.html"', vendor_text)
        self.assertIn('href="/directory/"', vendor_text)

        html_sample = b'<head><link href="/css/styles.css"><script src="/js/app.js"></script><a href="/img/a.png"></a><a href="/directory/img/b.png"></a></head>'
        html_rewritten = passenger_wsgi._rewrite_subpath_body(html_sample, "text/html", "/directory")
        self.assertIn(b'href="/directory/css/styles.css"', html_rewritten)
        self.assertIn(b'src="/directory/js/app.js"', html_rewritten)
        self.assertIn(b'href="/directory/img/a.png"', html_rewritten)
        self.assertIn(b'href="/directory/img/b.png"', html_rewritten)
        self.assertNotIn(b"/directory/directory/", html_rewritten)

        # 2. JSON rewriting for /img/ and /uploads/
        code_j, _, _, body_j = _call_wsgi("GET", "/directory/api/listings", script_name="/directory")
        self.assertEqual(code_j, 200)
        listings = json.loads(body_j.decode("utf-8"))["listings"]
        self.assertGreater(len(listings), 0)
        self.assertTrue(listings[0]["image"].startswith("/directory/img/"))
        self.assertFalse(listings[0]["image"].startswith("/directory/directory/"))

        # 3. Direct unit check of CSS & no-double-prefix rewriting
        css_in = b"body{background:url('/img/bg.png');mask:url(\"/uploads/a.webp\");icon:url(/img/i.jpg);dup:url('/directory/img/x.png')}"
        css_out = passenger_wsgi._rewrite_subpath_body(css_in, "text/css", "/directory")
        self.assertIn(b"url('/directory/img/bg.png')", css_out)
        self.assertIn(b'url("/directory/uploads/a.webp")', css_out)
        self.assertIn(b"url(/directory/img/i.jpg)", css_out)
        self.assertIn(b"url('/directory/img/x.png')", css_out)
        self.assertNotIn(b"/directory/directory/", css_out)

    def test_conditional_headers_stripped_to_avoid_304(self):
        code, _, _, body = _call_wsgi(
            "GET",
            "/directory/css/styles.css",
            script_name="/directory",
            headers={"If-Modified-Since": "Wed, 25 Nov 2026 10:00:00 GMT", "If-None-Match": '"etag-1"'},
        )
        self.assertEqual(code, 200)
        self.assertGreater(len(body), 0)

    def test_uploads_served_under_subpath(self):
        png_bytes = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\x0bIDATx\x9cc`\x00\x02"
            b"\x00\x00\x05\x00\x01\x0d\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        with open(os.path.join(self.temp_upload_dir, "wsgi_sample.png"), "wb") as f:
            f.write(png_bytes)

        code, _, hdrs, body = _call_wsgi("GET", "/directory/uploads/wsgi_sample.png", script_name="/directory")
        self.assertEqual(code, 200)
        self.assertEqual(hdrs.get("content-type"), "image/png")
        self.assertEqual(hdrs.get("x-content-type-options"), "nosniff")
        self.assertEqual(body, png_bytes)


if __name__ == "__main__":
    unittest.main()
