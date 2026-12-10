"""
Tests for Admin Rejected Applications separation, Submission Delete,
Fresh-Reset Wipe, Contact List aggregation, and Broadcast Promo Offers.
"""
import http.client
import json
import os
import subprocess
import tempfile
import threading
import unittest
from http.server import HTTPServer
from unittest.mock import patch

os.environ["LAGOS_TEST_MODE"] = "1"

import server.config as config
import server.db as db
from server.app import DirectoryAppHandler

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestAdminFreshAndBroadcastOffers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._orig_db_path = db.DB_PATH
        cls._orig_passkey = config.ADMIN_PASSKEY
        db.DB_PATH = os.path.join(cls._tmp.name, "test_admin_fresh.db")
        config.ADMIN_PASSKEY = "test_admin_secret_key"
        db.init_db()

        cls.server = HTTPServer(("127.0.0.1", 0), DirectoryAppHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        db.DB_PATH = cls._orig_db_path
        config.ADMIN_PASSKEY = cls._orig_passkey
        cls._tmp.cleanup()

    def _req(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = {"X-Admin-Key": "test_admin_secret_key"}
        if headers:
            hdrs.update(headers)
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        conn.close()
        try:
            data = json.loads(raw) if raw else {}
        except Exception:
            data = {"raw": raw}
        return resp.status, data

    def test_01_contacts_and_broadcast_offer(self):
        # Seed contacts across submissions and users (with a duplicate email in different case)
        sub1 = db.insert_submission({
            "business_name": "Ikoyi Bistro",
            "category": "restaurant",
            "area": "Ikoyi",
            "description": "Fine dining in Ikoyi.",
            "whatsapp": "+2348011112222",
            "contact_name": "Ada",
            "contact_email": "ada@ikoyibistro.ng",
            "rc_number": "RC123456",
        })
        db.insert_submission({
            "business_name": "VI Lounge",
            "category": "lounge",
            "area": "Victoria Island",
            "description": "Rooftop lounge in VI.",
            "whatsapp": "+2348033334444",
            "contact_name": "Tunde",
            "contact_email": "tunde@vilounge.ng",
            "rc_number": "RC654321",
        })
        db.upsert_user("uid_dup_1", "ADA@ikoyibistro.ng", "Ada Duplicate")

        st, data = self._req("GET", "/api/admin/contacts")
        self.assertEqual(st, 200)
        self.assertTrue(data["success"])
        emails = [c["email"].lower() for c in data["contacts"]]
        self.assertIn("ada@ikoyibistro.ng", emails)
        self.assertIn("tunde@vilounge.ng", emails)
        self.assertEqual(len(emails), len(set(emails)), "Contact emails must be deduplicated")

        sent_to = []
        def fake_send(to_email, bname, title, details, promo):
            sent_to.append((to_email.lower(), bname, title, promo))
            return True

        with patch("server.app.send_vendor_offer_email", side_effect=fake_send):
            st2, data2 = self._req("POST", "/api/admin/offers/send", body={
                "send_to_all": True,
                "offer_title": "December Promo",
                "offer_details": "50% off featured placement all week.",
                "promo_code": "LAGOS50",
            })
        self.assertEqual(st2, 200)
        self.assertTrue(data2["success"])
        self.assertTrue(data2["broadcast"])
        self.assertEqual(data2["total_recipients"], data["count"])
        self.assertEqual(data2["sent_count"], data["count"])
        self.assertIn("ada@ikoyibistro.ng", [x[0] for x in sent_to])
        self.assertIn("tunde@vilounge.ng", [x[0] for x in sent_to])

        # Test permanent deletion of a submission
        st_del, d_del = self._req("POST", f"/api/admin/submissions/{sub1}/delete")
        self.assertEqual(st_del, 200)
        self.assertTrue(d_del["success"])
        st_del2, _ = self._req("POST", f"/api/admin/submissions/{sub1}/delete")
        self.assertEqual(st_del2, 404)

    def test_02_reset_data_requires_confirm_and_wipes_all(self):
        st_bad, _ = self._req("POST", "/api/admin/reset-data", body={"confirm": "WRONG"})
        self.assertEqual(st_bad, 400)

        st_ok, d_ok = self._req("POST", "/api/admin/reset-data", body={"confirm": "WIPE_ALL_DATA"})
        self.assertEqual(st_ok, 200)
        self.assertTrue(d_ok["success"])

        st_sub, d_sub = self._req("GET", "/api/admin/submissions")
        self.assertEqual(st_sub, 200)
        self.assertEqual(len(d_sub["submissions"]), 0)

        st_list, d_list = self._req("GET", "/api/admin/listings")
        self.assertEqual(st_list, 200)
        self.assertEqual(len(d_list["listings"]), 0)

        st_contacts, d_contacts = self._req("GET", "/api/admin/contacts")
        self.assertEqual(st_contacts, 200)
        self.assertEqual(d_contacts["count"], 0)

    def test_03_admin_ui_separates_rejected_from_pending_and_broadcast_mode(self):
        with open(os.path.join(BASE_DIR, "admin.html"), "r", encoding="utf-8") as f:
            html = f.read()
        import re
        scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, flags=re.DOTALL | re.IGNORECASE)
        admin_js = "\n;\n".join(scripts)

        driver = f"const admin_js = {json.dumps(admin_js)};\n" + r"""
const vm = require('vm');
function makeEl(id) {
  return {
    id, value: '', textContent: '', innerHTML: '', className: '', required: true,
    disabled: false, style: {}, dataset: {}, children: [],
    classList: { toggle(){}, add(){}, remove(){} },
    setAttribute(){},
    appendChild(c){ this.children.push(c); return c; },
    addEventListener(){},
    querySelector(){ return null; },
  };
}
const ids = [
  'submissions-list', 'rejected-submissions-list', 'tab-count-pending', 'tab-count-rejected',
  'section-pending', 'section-rejected', 'section-requests', 'section-listings', 'section-reviews',
  'tab-btn-pending', 'tab-btn-rejected', 'tab-btn-requests', 'tab-btn-listings', 'tab-btn-reviews',
  'offer-modal', 'offer-to-email', 'offer-business-name', 'offer-title', 'offer-details',
  'offer-promo-code', 'offer-feedback', 'offer-submit-btn', 'offer-mode-single', 'offer-mode-all',
  'offer-single-recipient-fields', 'offer-broadcast-banner', 'offer-contact-count', 'offer-broadcast-count',
  'stat-listings-today', 'stat-total-listings', 'stat-featured', 'stat-pending', 'stat-apps-today',
  'stat-pending-reviews', 'tab-count-reviews'
];
const elements = {};
ids.forEach(i => elements[i] = makeEl(i));
const fetchCalls = [];
const sandbox = {
  console, URLSearchParams, encodeURIComponent,
  confirm: () => true, alert: () => {}, prompt: () => '',
  setInterval: () => 0,
  sessionStorage: { getItem: () => 'k', setItem(){}, removeItem(){} },
  document: {
    getElementById: id => elements[id] || null,
    createElement: tag => makeEl(tag),
    querySelectorAll: () => [],
    addEventListener(){},
  },
  fetch: async (url, opts = {}) => {
    fetchCalls.push({ url, opts });
    if (url.includes('/api/admin/submissions')) {
      return {
        ok: true, status: 200,
        json: async () => ({
          success: true,
          submissions: [
            { id: 's1', status: 'pending', business_name: 'Pending Spot', category: 'hotel', area: 'Ikoyi', description: 'Nice', contact_name: 'A', contact_email: 'a@b.com', whatsapp: '+234801' },
            { id: 's2', status: 'rejected', business_name: 'Rejected Spot', category: 'hotel', area: 'VI', description: 'Nope', notes: 'CAC mismatch', contact_name: 'B', contact_email: 'b@b.com', whatsapp: '+234802' },
          ]
        })
      };
    }
    if (url.includes('/api/admin/contacts')) {
      return { ok: true, status: 200, json: async () => ({ success: true, count: 5, contacts: [] }) };
    }
    if (url.includes('/api/admin/offers/send')) {
      return { ok: true, status: 200, json: async () => ({ success: true, broadcast: true, message: 'Sent to 5 contacts.' }) };
    }
    return { ok: true, status: 200, json: async () => ({ success: true }) };
  },
  location: { pathname: '/admin.html', reload(){} },
  window: null,
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(admin_js, sandbox);
(async () => {
  await sandbox.loadSubmissions();
  const pendingHtml = elements['submissions-list'].children.map(c => c.innerHTML).join('\n');
  const rejectedHtml = elements['rejected-submissions-list'].children.map(c => c.innerHTML).join('\n');

  sandbox.openOfferModal('', '');
  sandbox.setOfferMode('all');
  elements['offer-title'].value = 'Holiday Deal';
  elements['offer-details'].value = 'Save 30%';
  await sandbox.submitOfferModal({ preventDefault(){} });

  const offerCall = fetchCalls.find(c => c.url.includes('/api/admin/offers/send'));
  const offerBody = offerCall ? JSON.parse(offerCall.opts.body) : null;

  console.log(JSON.stringify({
    pendingCount: elements['tab-count-pending'].textContent,
    rejectedCount: elements['tab-count-rejected'].textContent,
    pendingHasPendingSpot: pendingHtml.includes('Pending Spot'),
    pendingHasRejectedSpot: pendingHtml.includes('Rejected Spot'),
    rejectedHasRejectedSpot: rejectedHtml.includes('Rejected Spot'),
    rejectedHasReason: rejectedHtml.includes('CAC mismatch'),
    offerBody,
  }));
})();
"""
        proc = subprocess.run(["node"], input=driver, capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, f"Node VM error: {proc.stderr}")
        res = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(res["pendingCount"], 1)
        self.assertEqual(res["rejectedCount"], 1)
        self.assertTrue(res["pendingHasPendingSpot"])
        self.assertFalse(res["pendingHasRejectedSpot"], "Rejected application must NOT appear in Pending Applications")
        self.assertTrue(res["rejectedHasRejectedSpot"], "Rejected application must appear in Rejected tab")
        self.assertTrue(res["rejectedHasReason"], "Rejection reason should be visible in Rejected tab")
        self.assertIsNotNone(res["offerBody"])
        self.assertTrue(res["offerBody"]["send_to_all"])


if __name__ == "__main__":
    unittest.main()
