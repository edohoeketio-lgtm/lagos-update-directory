"""
Security Audit Hardening Regression Suite.
Verifies all remediations from the rigorous full-stack security audit:
- Email CRLF / header injection neutralization
- Vendor login brute-force rate limiting & password length caps
- HSTS and Cache-Control: no-store on sensitive API endpoints
- Open redirect prevention in js/auth.js (signInWithGoogle)
- Pre-decode base64 photo size guard
"""
import http.client
import json
import os
import subprocess
import tempfile
import threading
import unittest
from http.server import HTTPServer

os.environ["LAGOS_TEST_MODE"] = "1"

import server.app as app_mod
import server.config as config
import server.db as db
from server.email_service import _sanitize_header_value
from server.validators import process_uploaded_photos

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestSecurityAuditHardening(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._orig_db_path = db.DB_PATH
        cls._orig_passkey = config.ADMIN_PASSKEY
        db.DB_PATH = os.path.join(cls._tmp.name, "sec_audit.db")
        config.ADMIN_PASSKEY = "sec_audit_admin_key"
        db.init_db()

        cls.server = HTTPServer(("127.0.0.1", 0), app_mod.DirectoryAppHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        db.DB_PATH = cls._orig_db_path
        config.ADMIN_PASSKEY = cls._orig_passkey
        app_mod.login_limiter.clear()
        app_mod.payment_limiter.clear()
        app_mod.public_write_limiter.clear()
        app_mod.view_limiter.clear()
        app_mod.offer_broadcast_limiter.clear()
        cls._tmp.cleanup()

    def setUp(self):
        app_mod.login_limiter.clear()
        app_mod.payment_limiter.clear()
        app_mod.public_write_limiter.clear()
        app_mod.view_limiter.clear()
        app_mod.offer_broadcast_limiter.clear()

    def _req(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = dict(headers or {})
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        conn.close()
        try:
            data = json.loads(raw) if raw else {}
        except Exception:
            data = {"raw": raw}
        return resp.status, data, resp_headers

    def test_01_email_header_crlf_injection_stripped(self):
        injected = "Offer\r\nBcc: attacker@evil.com\nX-Evil: 1"
        cleaned = _sanitize_header_value(injected)
        self.assertNotIn("\r", cleaned)
        self.assertNotIn("\n", cleaned)
        self.assertEqual(cleaned, "OfferBcc: attacker@evil.comX-Evil: 1")

    def test_02_hsts_and_no_store_headers_on_sensitive_routes(self):
        st, _, hdrs = self._req("GET", "/api/admin/metrics", headers={"X-Admin-Key": "sec_audit_admin_key"})
        self.assertEqual(st, 200)
        self.assertIn("max-age=31536000", hdrs.get("strict-transport-security", ""))
        self.assertIn("no-store", hdrs.get("cache-control", ""))

        st2, _, hdrs2 = self._req("GET", "/api/payments/config")
        self.assertEqual(st2, 200)
        self.assertIn("no-store", hdrs2.get("cache-control", ""))
        self.assertIn("max-age=31536000", hdrs2.get("strict-transport-security", ""))

    def test_03_vendor_login_bruteforce_lockout_and_password_cap(self):
        # Register rejects password > 128 chars
        st_reg, _, _ = self._req("POST", "/api/vendor/register", body={
            "email": "longpw@lagos.ng",
            "password": "A" * 129,
            "business_name": "Long PW Biz",
        })
        self.assertEqual(st_reg, 422)

        # Repeated failed logins trigger 429 lockout
        for i in range(15):
            st, data, _ = self._req("POST", "/api/vendor/login", body={
                "email": "nobody@lagos.ng",
                "password": f"WrongPass{i}!",
            })
            self.assertEqual(st, 401)
            self.assertEqual(data.get("error"), "Invalid email or password.")

        st_locked, _, _ = self._req("POST", "/api/vendor/login", body={
            "email": "nobody@lagos.ng",
            "password": "WrongPassFinal!",
        })
        self.assertEqual(st_locked, 429)

    def test_04_oversized_base64_photo_rejected_before_decode(self):
        huge_b64 = "data:image/jpeg;base64," + ("A" * 9_000_000)
        res = process_uploaded_photos([huge_b64], "subtest99")
        self.assertEqual(res, [])

    def test_05_auth_js_blocks_open_redirect(self):
        with open(os.path.join(BASE_DIR, "js", "auth.js"), "r", encoding="utf-8") as f:
            auth_js = f.read()

        driver = f"const auth_js = {json.dumps(auth_js)};\n" + r"""
const vm = require('vm');
const redirects = [];
const sandbox = {
  console, URL, URLSearchParams, encodeURIComponent, atob,
  localStorage: { getItem: () => null, setItem(){}, removeItem(){} },
  document: { querySelector: () => null },
  window: null,
  location: {
    origin: 'https://lagosupdates.com',
    pathname: '/directory/vendor.html',
    search: '',
    hash: '',
    _href: 'https://lagosupdates.com/directory/vendor.html',
    get href() { return this._href; },
    set href(v) { redirects.push(v); this._href = v; }
  },
  history: { replaceState(){} },
  fetch: async () => ({ ok: false, status: 401, json: async () => ({}) }),
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(auth_js, sandbox);

(async () => {
  await sandbox.LagosAuth.signInWithGoogle('https://evil.example/steal');
  await sandbox.LagosAuth.signInWithGoogle('//evil.example/steal');
  await sandbox.LagosAuth.signInWithGoogle('/vendor.html');
  console.log(JSON.stringify(redirects));
})();
"""
        proc = subprocess.run(["node"], input=driver, capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, f"Node VM error: {proc.stderr}")
        redirects = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(len(redirects), 3)
        self.assertNotIn("evil.example", redirects[0])
        self.assertNotIn("evil.example", redirects[1])
        self.assertIn("lagosupdates.com%2Fdirectory%2Fvendor.html", redirects[2])

    def test_06_price_override_ngn_applies_to_all_tiers_when_set(self):
        import importlib
        orig_override = os.environ.get("PRICE_OVERRIDE_NGN")
        orig_test_mode = os.environ.get("LAGOS_TEST_MODE")
        try:
            os.environ["LAGOS_TEST_MODE"] = "0"
            os.environ["PRICE_OVERRIDE_NGN"] = "1000"
            importlib.reload(config)
            self.assertEqual(config.get_plan_pricing("verified")["amount"], 1000)
            self.assertEqual(config.get_plan_pricing("featured_1w")["amount"], 1000)
            self.assertEqual(config.get_plan_pricing("featured_2w")["amount"], 1000)
            self.assertEqual(config.get_plan_pricing("featured")["amount"], 1000)
            self.assertEqual(config.get_boost_pricing("1_week")["amount"], 1000)
            self.assertEqual(config.get_renewal_pricing("1_month")["amount"], 1000)
        finally:
            if orig_override is None:
                os.environ.pop("PRICE_OVERRIDE_NGN", None)
            else:
                os.environ["PRICE_OVERRIDE_NGN"] = orig_override
            if orig_test_mode is None:
                os.environ.pop("LAGOS_TEST_MODE", None)
            else:
                os.environ["LAGOS_TEST_MODE"] = orig_test_mode
            importlib.reload(config)

    def test_07_telemetry_config_exposes_ga4_and_csp_allows_ga(self):
        st, data, _ = self._req("GET", "/api/telemetry/config")
        self.assertEqual(st, 200)
        self.assertTrue(data.get("success"))
        self.assertIn("ga_measurement_id", data)
        self.assertIn("https://www.googletagmanager.com", app_mod._HTML_CSP)
        self.assertIn("https://*.google-analytics.com", app_mod._HTML_CSP)

        with open(os.path.join(BASE_DIR, "js", "telemetry.js"), "r", encoding="utf-8") as f:
            tel_js = f.read()
        driver = f"const tel_js = {json.dumps(tel_js)};\n" + r"""
const vm = require('vm');
const appendedSrcs = [];
const sandbox = {
  console, encodeURIComponent, Date,
  localStorage: { getItem: () => null, setItem(){}, removeItem(){} },
  document: {
    body: { dataset: { page: 'home' } },
    head: { appendChild(el){ appendedSrcs.push(el.src); } },
    querySelector: () => null,
    getElementsByTagName: () => [],
    createElement: () => ({ async: false, src: '' }),
  },
  window: null,
  location: { origin: 'https://lagosupdates.com', pathname: '/' },
  fetch: async () => ({ ok: false, json: async () => ({}) }),
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(tel_js, sandbox);
sandbox.setGoogleAnalyticsId('javascript:alert(1)');
sandbox.setGoogleAnalyticsId('G-12345ABCDE');
console.log(JSON.stringify({ gaId: sandbox.GA_MEASUREMENT_ID || '', appendedSrcs }));
"""
        proc = subprocess.run(["node"], input=driver, capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, f"Node VM error: {proc.stderr}")
        out = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(out["gaId"], "G-12345ABCDE")
        self.assertEqual(out["appendedSrcs"], ["https://www.googletagmanager.com/gtag/js?id=G-12345ABCDE"])


if __name__ == "__main__":
    unittest.main()
