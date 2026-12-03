"""
Milestone 5 Portal Behavioral & Security Verification Suite.
Exercises vendor.html and admin.html inline scripts via Node.js VM DOM simulation
and syntax validation without leaving temporary files in the repository.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _extract_inline_scripts(html_filename: str) -> str:
    path = os.path.join(BASE_DIR, html_filename)
    with open(path, "r", encoding="utf-8") as f:
        html = f.read()
    blocks = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)</script>", html, re.IGNORECASE)
    return "\n;\n".join(blocks)


def _run_node_json(js_driver: str) -> dict:
    proc = subprocess.run(
        ["node", "-"],
        input=js_driver,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
    )
    if proc.returncode != 0:
        raise AssertionError(f"Node execution failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return json.loads(proc.stdout.strip())


@unittest.skipUnless(shutil.which("node"), "Node.js is required for M5 portal behavioral checks")
class TestM5Portals(unittest.TestCase):

    def test_inline_scripts_pass_node_syntax_check(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            for fname in ("vendor.html", "admin.html"):
                js_code = _extract_inline_scripts(fname)
                self.assertTrue(js_code.strip(), f"{fname} missing inline script")
                out_path = os.path.join(tmpdir, f"{fname}.js")
                with open(out_path, "w", encoding="utf-8") as f:
                    f.write(js_code)
                res = subprocess.run(["node", "--check", out_path], capture_output=True, text=True, timeout=10)
                self.assertEqual(res.returncode, 0, f"node --check failed for {fname}: {res.stderr}")

    def test_vendor_portal_xss_pricing_onclose_logout_and_delete(self):
        vendor_js = _extract_inline_scripts("vendor.html")
        driver = r"""
const vm = require('vm');
const vendorJs = __VENDOR_JS__;

function makeEl(id) {
  return {
    id,
    style: {},
    value: '',
    textContent: '',
    innerHTML: '',
    dataset: {},
    children: [],
    classList: {
      _set: new Set(),
      toggle(c, force) { if (force) this._set.add(c); else this._set.delete(c); },
      add(c) { this._set.add(c); },
      remove(c) { this._set.delete(c); }
    },
    attributes: {},
    setAttribute(k, v) { this.attributes[k] = String(v); },
    appendChild(child) { this.children.push(child); },
    addEventListener() {},
    closest() { return null; }
  };
}

const elements = {};
[
  'tab-login', 'tab-register', 'form-login', 'form-register', 'login-error', 'reg-error',
  'auth-section', 'dashboard-section', 'nav-user-bar', 'nav-user-email', 'dash-greeting',
  'listings-list', 'edit-modal-wrap', 'boost-modal-wrap', 'boost-listing-id',
  'boost-title-1_week', 'boost-title-2_weeks', 'boost-title-1_month'
].forEach(id => { elements[id] = makeEl(id); });

const storage = new Map([
  ['lagos_vendor_token', 'tok_abc'],
  ['lagos_session_token', 'tok_abc']
]);

const fetchCalls = [];
let tokenSeenInsideSignOut = null;

const sandbox = {
  console: { log(){}, info(){}, warn(){}, error(){} },
  alert() {},
  confirm: () => true,
  prompt: () => '   ',
  URLSearchParams: URLSearchParams,
  localStorage: {
    getItem: k => storage.has(k) ? storage.get(k) : null,
    setItem: (k, v) => storage.set(k, String(v)),
    removeItem: k => storage.delete(k)
  },
  document: {
    getElementById: id => elements[id] || null,
    querySelector: sel => sel.includes('boost_duration') ? { value: '2_weeks' } : null,
    querySelectorAll: () => [],
    createElement: tag => makeEl(tag),
    addEventListener() {}
  },
  fetch: async (url, opts = {}) => {
    fetchCalls.push({ url, method: opts.method || 'GET', body: opts.body || null });
    return { ok: true, status: 200, json: async () => ({ success: true, message: 'ok', submissions: [], listings: [] }) };
  },
  window: null
};
sandbox.window = sandbox;
sandbox.location = { search: '', href: '' };
sandbox.appUrl = p => '/directory' + (p.startsWith('/') ? p : '/' + p);
sandbox.ensurePaymentConfig = async () => ({});
sandbox.getPaymentPricing = async () => ({
  plans: {
    verified: { label: 'Standard Verified Listing', amount: 30000, active_days: 30, featured_days: 0, promoted: false },
    featured_1w: { label: '1-Week Featured', amount: 35000, active_days: 30, featured_days: 7, promoted: true },
    featured_2w: { label: '2-Week Featured', amount: 60000, active_days: 30, featured_days: 14, promoted: true },
    featured: { label: '1-Month Featured', amount: 100000, active_days: 30, featured_days: 30, promoted: true }
  },
  boosts: {
    '1_week': { label: '1-Week Featured Boost', amount: 35000, days: 7 },
    '2_weeks': { label: '2-Week Featured Boost', amount: 60000, days: 14 },
    '1_month': { label: '1-Month Featured Boost', amount: 100000, days: 30 }
  },
  renewal: {
    '1_month': { label: 'Monthly Listing Renewal', amount: 30000, days: 30 }
  }
});
sandbox.LagosAuth = {
  getToken: () => storage.get('lagos_session_token') || '',
  signOut: () => { tokenSeenInsideSignOut = storage.get('lagos_session_token') || ''; },
  onAuthStateChanged: () => {}
};
sandbox.payWithFlutterwave = async opts => {
  if (typeof opts.onClose === 'function') opts.onClose();
  if (typeof opts.onSuccess === 'function') await opts.onSuccess({ success: true });
  if (typeof opts.onClose === 'function') opts.onClose();
};

vm.runInNewContext(vendorJs + `\n;globalThis.__setVendorState = (v, s, l) => { currentVendor = v; currentSubmissions = s; currentListings = l; }; globalThis.__getPricing = () => cachedPricing;`, sandbox);

(async () => {
  await sandbox.loadPricingConfig();

  const escZero = sandbox.escapeHtml(0);
  const escXss = sandbox.escapeHtml('<script>alert(1)</script>');
  const sanUpload = sandbox.sanitizeUrl('/uploads/photo.jpg');
  const sanEvil = sandbox.sanitizeUrl('javascript:alert(1)');
  const sanProto = sandbox.sanitizeUrl('//evil.example/x.png');

  const curPricing = sandbox.__getPricing();
  const pVerified = sandbox.resolvePlanInfo({ plan_tier: 'verified' }, curPricing);
  const p1w = sandbox.resolvePlanInfo({ plan_tier: 'featured_1w' }, curPricing);
  const p2w = sandbox.resolvePlanInfo({ plan_tier: 'featured_2w' }, curPricing);
  const p1m = sandbox.resolvePlanInfo({ plan_tier: 'featured' }, curPricing);

  sandbox.__setVendorState(
    { id: 'v1', email: 'v@lagos.ng', business_name: 'Owner' },
    [
      { id: 'sub-acc-1', status: 'accepted', payment_status: 'unpaid', plan_tier: 'featured_1w', business_name: '<img src=x onerror=alert(1)>Spot' },
      { id: 'sub-rej-1', status: 'rejected', plan_tier: 'verified', business_name: 'Bad<script>x</script>', notes: '<svg onload=alert(1)>', category: 'dining', rc_number: 'RC123' }
    ],
    [
      {
        id: 'lst-1',
        name: 'Cafe "Evil" & <script>x</script>',
        area: 'Ikoyi',
        category: 'dining',
        priceRange: '₦25,000',
        is_active: false,
        promoted: false,
        views_count: 12,
        pending_request: { type: '<script>edit</script>' }
      }
    ]
  );
  sandbox.renderDashboard();
  const renderedHtml = elements['listings-list'].children.map(c => c.innerHTML).join('\n');

  fetchCalls.length = 0;
  await sandbox.requestRenewal('lst-1');
  await sandbox.submitBoostRequest({ preventDefault(){} });
  const renewOrBoostPosts = fetchCalls.filter(c => c.url.includes('/renew') || c.url.includes('/boost'));

  await sandbox.requestDelete('lst-1');
  const deletePostsWhitespace = fetchCalls.filter(c => c.url.includes('/request-delete'));

  sandbox.vendorLogout();

  console.log(JSON.stringify({
    escZero,
    escXss,
    sanUpload,
    sanEvil,
    sanProto,
    amounts: [pVerified.amount, p1w.amount, p2w.amount, p1m.amount],
    renderedHtml,
    renewOrBoostCount: renewOrBoostPosts.length,
    deleteWhitespaceCount: deletePostsWhitespace.length,
    tokenSeenInsideSignOut
  }));
})();
""".replace("__VENDOR_JS__", json.dumps(vendor_js))

        res = _run_node_json(driver)
        self.assertEqual(res["escZero"], "0")
        self.assertEqual(res["escXss"], "&lt;script&gt;alert(1)&lt;/script&gt;")
        self.assertEqual(res["sanUpload"], "/directory/uploads/photo.jpg")
        self.assertEqual(res["sanEvil"], "")
        self.assertEqual(res["sanProto"], "")
        self.assertEqual(res["amounts"], [30000, 35000, 60000, 100000])
        html_out = res["renderedHtml"]
        self.assertNotIn("<script>", html_out)
        self.assertNotIn("<img src=x", html_out)
        self.assertNotIn("<svg", html_out)
        self.assertNotIn('onclick="', html_out)
        self.assertIn("⏸ Paused / Hidden", html_out)
        self.assertIn("Subscription status: <b>Paused</b>", html_out)
        self.assertIn("₦35,000", html_out)
        self.assertIn("/directory/listing.html?id=lst-1", html_out)
        self.assertEqual(res["renewOrBoostCount"], 0, "onClose must never auto-POST /renew or /boost")
        self.assertEqual(res["deleteWhitespaceCount"], 0, "Whitespace-only delete reason must be rejected client-side")
        self.assertEqual(res["tokenSeenInsideSignOut"], "tok_abc", "vendorLogout must call LagosAuth.signOut() before clearing storage")

    def test_admin_portal_xss_escaping_pricing_and_controls(self):
        admin_js = _extract_inline_scripts("admin.html")
        driver = r"""
const vm = require('vm');
const adminJs = __ADMIN_JS__;

function makeEl(id) {
  return {
    id,
    style: {},
    value: '',
    textContent: '',
    innerHTML: '',
    dataset: {},
    children: [],
    disabled: false,
    classList: {
      _set: new Set(),
      toggle(c, force) { if (force) this._set.add(c); else this._set.delete(c); },
      add(c) { this._set.add(c); },
      remove(c) { this._set.delete(c); }
    },
    setAttribute() {},
    appendChild(child) { this.children.push(child); },
    addEventListener() {}
  };
}

const elements = {};
[
  'admin-gate-modal', 'gate-passkey', 'gate-error', 'photo-viewer-modal', 'photo-viewer-img',
  'stat-listings-today', 'stat-total-listings', 'stat-featured', 'stat-pending',
  'stat-apps-today', 'stat-pending-reviews', 'tab-count-reviews', 'tab-count-pending',
  'tab-count-requests', 'tab-count-listings', 'submissions-list', 'requests-list',
  'live-listings-list', 'reviews-list', 'offer-modal', 'offer-to-email',
  'offer-business-name', 'offer-title', 'offer-details', 'offer-promo-code',
  'offer-feedback', 'offer-submit-btn'
].forEach(id => { elements[id] = makeEl(id); });

const fetchCalls = [];
const mockSubs = [{
  id: 'sub-1',
  business_name: 'Biz <script>alert(1)</script>',
  category: 'dining',
  area: 'Lekki',
  rc_number: 'RC 100',
  contact_name: 'Bob "X"',
  contact_email: 'bob@lagos.ng',
  whatsapp: '08012345678',
  description: '<img src=x onerror=alert(1)>Nice place',
  plan_tier: 'featured_2w',
  status: 'pending',
  payment_status: 'unpaid',
  created_at: '2026-12-01',
  photos: ['/uploads/a.png', 'javascript:alert(1)'],
  drive_link: 'https://drive.google.com/folder/1'
}];
const mockListings = [{
  id: 'lst-9',
  name: 'Spot <img src=x onerror=alert(2)>',
  category: 'hotel',
  area: 'Ikoyi',
  priceRange: '₦90,000',
  views_count: 42,
  is_active: false,
  promoted: false,
  featured_until: ''
}];
const mockReqs = [{
  id: 'req-1',
  request_type: 'delete',
  listing_id: 'lst-9',
  listing_name: 'Spot <script>1</script>',
  vendor_email: 'v@lagos.ng',
  vendor_whatsapp: '080111',
  payload: { reason: '<svg onload=alert(3)>Closing' }
}];
const mockRevs = [{
  id: 'rev-1',
  listing_id: 'lst-9',
  listing_name: 'Spot <script>4</script>',
  listing_area: 'Ikoyi',
  user_name: 'Ada <img src=x>',
  user_email: 'ada@lagos.ng',
  star_rating: 99,
  comment: '<b>Great</b>',
  created_at: '2026-12-01T10:00:00Z'
}];

const sandbox = {
  console: { log(){}, info(){}, warn(){}, error(){} },
  alert() {},
  confirm: () => true,
  prompt: () => 'ok',
  sessionStorage: {
    _m: new Map([['lagos_admin_key', 'secret-key']]),
    getItem(k) { return this._m.get(k) || null; },
    setItem(k, v) { this._m.set(k, String(v)); },
    removeItem(k) { this._m.delete(k); }
  },
  document: {
    getElementById: id => elements[id] || null,
    querySelectorAll: () => [],
    createElement: tag => makeEl(tag),
    addEventListener() {}
  },
  fetch: async (url, opts = {}) => {
    fetchCalls.push({ url, method: opts.method || 'GET', headers: opts.headers || {}, body: opts.body || null });
    if (url.includes('/api/payments/config')) {
      return {
        ok: true, status: 200,
        json: async () => ({
          plans: {
            verified: { label: 'Standard Verified Listing', amount: 30000, active_days: 30, featured_days: 0, promoted: false },
            featured_1w: { label: '1-Week Featured', amount: 35000, active_days: 30, featured_days: 7, promoted: true },
            featured_2w: { label: '2-Week Featured', amount: 60000, active_days: 30, featured_days: 14, promoted: true },
            featured: { label: '1-Month Featured', amount: 100000, active_days: 30, featured_days: 30, promoted: true }
          },
          boosts: {
            '1_week': { label: '1-Week Featured Boost', amount: 35000, days: 7 },
            '2_weeks': { label: '2-Week Featured Boost', amount: 60000, days: 14 },
            '1_month': { label: '1-Month Featured Boost', amount: 100000, days: 30 }
          },
          renewal: { '1_month': { label: 'Monthly Listing Renewal', amount: 30000, days: 30 } }
        })
      };
    }
    if (url.includes('/api/admin/metrics')) {
      return { ok: true, status: 200, json: async () => ({ success: true, listings_today: 1, total_listings: 5, featured_spots: 1, total_pending: 1, submissions_today: 1, pending_reviews: 1 }) };
    }
    if (url.includes('/api/admin/submissions')) return { ok: true, status: 200, json: async () => ({ submissions: mockSubs }) };
    if (url.includes('/api/admin/listings')) return { ok: true, status: 200, json: async () => ({ listings: mockListings }) };
    if (url.includes('/api/admin/requests')) return { ok: true, status: 200, json: async () => ({ requests: mockReqs }) };
    if (url.includes('/api/admin/reviews')) return { ok: true, status: 200, json: async () => ({ reviews: mockRevs }) };
    if (url.includes('/api/admin/offers/send')) return { ok: true, status: 200, json: async () => ({ success: true, message: 'Promotional offer email dispatched to partner@lagos.ng.' }) };
    return { ok: true, status: 200, json: async () => ({ success: true, message: 'ok' }) };
  },
  window: null
};
sandbox.window = sandbox;
sandbox.location = { reload(){} };
sandbox.appUrl = p => '/directory' + (p.startsWith('/') ? p : '/' + p);

vm.runInNewContext(adminJs, sandbox);

(async () => {
  await sandbox.loadAdminPaymentConfig();
  await sandbox.loadSubmissions();
  await sandbox.loadLiveListings();
  await sandbox.loadRequests();
  await sandbox.loadReviews();

  sandbox.openPhotoViewer('javascript:alert(1)');
  const imgAfterBadPhoto = elements['photo-viewer-img'].src || '';
  sandbox.openPhotoViewer('/uploads/ok.png');
  const imgAfterGoodPhoto = elements['photo-viewer-img'].src || '';

  elements['offer-to-email'].value = 'partner@lagos.ng';
  elements['offer-business-name'].value = 'Eko';
  elements['offer-title'].value = 'Promo';
  elements['offer-details'].value = 'Save 20%';
  elements['offer-promo-code'].value = 'LAGOS20';
  await sandbox.submitOfferModal({ preventDefault(){} });

  const subsHtml = elements['submissions-list'].children.map(c => c.innerHTML).join('\n');
  const listingsHtml = elements['live-listings-list'].children.map(c => c.innerHTML).join('\n');
  const reqsHtml = elements['requests-list'].children.map(c => c.innerHTML).join('\n');
  const revsHtml = elements['reviews-list'].children.map(c => c.innerHTML).join('\n');

  const offerCall = fetchCalls.find(c => c.url.includes('/api/admin/offers/send'));

  console.log(JSON.stringify({
    escZero: sandbox.escapeHtml(0),
    sanUpload: sandbox.sanitizeUrl('/uploads/a.png'),
    sanBad: sandbox.sanitizeUrl('javascript:alert(1)'),
    imgAfterBadPhoto,
    imgAfterGoodPhoto,
    subsHtml,
    listingsHtml,
    reqsHtml,
    revsHtml,
    offerUrl: offerCall ? offerCall.url : '',
    offerFeedback: elements['offer-feedback'].textContent
  }));
})();
""".replace("__ADMIN_JS__", json.dumps(admin_js))

        res = _run_node_json(driver)
        self.assertEqual(res["escZero"], "0")
        self.assertEqual(res["sanUpload"], "/directory/uploads/a.png")
        self.assertEqual(res["sanBad"], "")
        self.assertEqual(res["imgAfterBadPhoto"], "")
        self.assertEqual(res["imgAfterGoodPhoto"], "/directory/uploads/ok.png")

        combined = "\n".join([res["subsHtml"], res["listingsHtml"], res["reqsHtml"], res["revsHtml"]])
        self.assertNotIn("<script>", combined)
        self.assertNotIn("<img src=x", combined)
        self.assertNotIn("<svg", combined)
        self.assertNotIn('onclick="', combined)
        self.assertNotIn("javascript:alert", combined)

        self.assertIn('data-action="accept-submission"', res["subsHtml"])
        self.assertIn("₦60,000", res["subsHtml"])
        self.assertIn('data-action="toggle-active"', res["listingsHtml"])
        self.assertIn("/directory/listing.html?id=lst-9", res["listingsHtml"])
        self.assertIn("/directory/listing.html?id=lst-9", res["revsHtml"])
        self.assertEqual(res["offerUrl"], "/directory/api/admin/offers/send")
        self.assertIn("partner@lagos.ng", res["offerFeedback"])

    def test_admin_sanitize_url_plan_sync_and_error_alerts(self):
        admin_js = _extract_inline_scripts("admin.html")
        telemetry_path = os.path.join(BASE_DIR, "js", "telemetry.js")
        with open(telemetry_path, "r", encoding="utf-8") as f:
            telemetry_js = f.read()

        driver = r"""
const vm = require('vm');
const telemetryJs = __TELEMETRY_JS__;
const adminJs = __ADMIN_JS__;

function makeNode(id, tagName = 'DIV') {
  const listeners = {};
  return {
    id,
    tagName,
    style: {},
    value: '',
    textContent: '',
    innerHTML: '',
    className: '',
    dataset: {},
    children: [],
    disabled: false,
    _selectors: {},
    classList: {
      _set: new Set(),
      toggle(c, force) { if (force) this._set.add(c); else this._set.delete(c); },
      add(c) { this._set.add(c); },
      remove(c) { this._set.delete(c); }
    },
    getAttribute() { return null; },
    setAttribute() {},
    appendChild(child) { this.children.push(child); },
    addEventListener(type, fn) {
      listeners[type] = listeners[type] || [];
      listeners[type].push(fn);
    },
    dispatchEvent(evt) {
      (listeners[evt.type] || []).forEach(fn => fn(evt));
    },
    closest(sel) {
      if (sel === 'select.admin-plan-select' && this.className.includes('admin-plan-select')) return this;
      if (sel === '.sub-card' && this._card) return this._card;
      return null;
    },
    querySelector(sel) {
      return this._selectors[sel] || null;
    }
  };
}

const elements = {};
[
  'admin-gate-modal', 'gate-passkey', 'gate-error', 'photo-viewer-modal', 'photo-viewer-img',
  'stat-listings-today', 'stat-total-listings', 'stat-featured', 'stat-pending',
  'stat-apps-today', 'stat-pending-reviews', 'tab-count-reviews', 'tab-count-pending',
  'tab-count-requests', 'tab-count-listings', 'submissions-list', 'requests-list',
  'live-listings-list', 'reviews-list', 'offer-modal', 'offer-to-email',
  'offer-business-name', 'offer-title', 'offer-details', 'offer-promo-code',
  'offer-feedback', 'offer-submit-btn'
].forEach(id => { elements[id] = makeNode(id); });

const docListeners = {};
const alerts = [];
let nextFetchFail = false;

const sandbox = {
  console: { log(){}, info(){}, warn(){}, error(){} },
  URL: URL,
  setInterval: () => 0,
  setTimeout: () => 0,
  alert(msg) { alerts.push(String(msg)); },
  confirm: () => true,
  prompt: () => 'ok',
  localStorage: { getItem: () => null, setItem(){}, removeItem(){} },
  sessionStorage: {
    _m: new Map([['lagos_admin_key', 'secret-key']]),
    getItem(k) { return this._m.get(k) || null; },
    setItem(k, v) { this._m.set(k, String(v)); },
    removeItem(k) { this._m.delete(k); }
  },
  document: {
    getElementById: id => elements[id] || null,
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: tag => makeNode('', tag),
    addEventListener(type, fn) {
      docListeners[type] = docListeners[type] || [];
      docListeners[type].push(fn);
    }
  },
  fetch: async (url) => {
    if (nextFetchFail) {
      return { ok: false, status: 500, json: async () => ({ success: false, error: 'Simulated failure' }) };
    }
    if (url.includes('/api/payments/config')) {
      return {
        ok: true, status: 200,
        json: async () => ({
          plans: {
            verified: { label: 'Standard Verified Listing', amount: 30000, active_days: 30, featured_days: 0, promoted: false },
            featured_1w: { label: '1-Week Featured', amount: 35000, active_days: 30, featured_days: 7, promoted: true },
            featured_2w: { label: '2-Week Featured', amount: 60000, active_days: 30, featured_days: 14, promoted: true },
            featured: { label: '1-Month Featured', amount: 100000, active_days: 30, featured_days: 30, promoted: true }
          },
          boosts: {
            '1_week': { label: '1-Week Featured Boost', amount: 35000, days: 7 },
            '2_weeks': { label: '2-Week Featured Boost', amount: 60000, days: 14 },
            '1_month': { label: '1-Month Featured Boost', amount: 100000, days: 30 }
          },
          renewal: { '1_month': { label: 'Monthly Listing Renewal', amount: 30000, days: 30 } }
        })
      };
    }
    if (url.includes('/api/admin/metrics')) {
      return { ok: true, status: 200, json: async () => ({ success: true, listings_today: 0, total_listings: 0, featured_spots: 0, total_pending: 0, submissions_today: 0, pending_reviews: 0 }) };
    }
    return { ok: true, status: 200, json: async () => ({ success: true, submissions: [], listings: [], requests: [], reviews: [] }) };
  },
  window: null,
  __APP_BASE__: '/directory',
  location: { pathname: '/directory/admin.html', reload(){} }
};
sandbox.window = sandbox;

vm.runInNewContext(telemetryJs + '\n;\n' + adminJs, sandbox);

(async () => {
  await Promise.all((docListeners['DOMContentLoaded'] || []).map(fn => fn()));

  const sanBackslash = sandbox.sanitizeUrl('/\\evil.com/x.png');
  const sanApiPath = sandbox.sanitizeUrl('/api/admin/metrics');
  const sanUploadsMounted = sandbox.sanitizeUrl('/uploads/a.png');
  const sanDirUploadsMounted = sandbox.sanitizeUrl('/directory/uploads/a.png');
  const sanImgMounted = sandbox.sanitizeUrl('/img/logo.png');

  sandbox.__APP_BASE__ = '';
  sandbox.location.pathname = '/admin.html';
  const sanUploadsRoot = sandbox.sanitizeUrl('/uploads/a.png');
  const sanDirUploadsRoot = sandbox.sanitizeUrl('/directory/uploads/a.png');
  sandbox.__APP_BASE__ = '/directory';

  const card = makeNode('card-1', 'DIV');
  const acceptBtn = makeNode('accept-btn', 'BUTTON');
  acceptBtn.className = 'btn-approve-featured';
  const approveBtn = makeNode('approve-btn', 'BUTTON');
  approveBtn.dataset.featured = '1';
  card._selectors['button[data-action="accept-submission"]'] = acceptBtn;
  card._selectors['button[data-action="approve-submission"]'] = approveBtn;

  const planSelect = makeNode('plan-sel', 'SELECT');
  planSelect.className = 'admin-plan-select';
  planSelect._card = card;

  planSelect.value = 'verified';
  elements['submissions-list'].dispatchEvent({ type: 'change', target: planSelect });
  const afterVerified = {
    featured: approveBtn.dataset.featured,
    acceptText: acceptBtn.textContent,
    acceptClass: acceptBtn.className
  };

  planSelect.value = 'featured_1w';
  elements['submissions-list'].dispatchEvent({ type: 'change', target: planSelect });
  const afterFeatured1w = {
    featured: approveBtn.dataset.featured,
    acceptText: acceptBtn.textContent,
    acceptClass: acceptBtn.className
  };

  nextFetchFail = true;
  alerts.length = 0;
  await sandbox.handleTogglePromoted('lst-1');
  await sandbox.handleAdminBoost('lst-1', 7);
  await sandbox.handleDeleteListing('lst-1', 'Test Biz');

  console.log(JSON.stringify({
    sanBackslash,
    sanApiPath,
    sanUploadsMounted,
    sanDirUploadsMounted,
    sanImgMounted,
    sanUploadsRoot,
    sanDirUploadsRoot,
    afterVerified,
    afterFeatured1w,
    errorAlerts: alerts
  }));
})();
""".replace("__TELEMETRY_JS__", json.dumps(telemetry_js)).replace("__ADMIN_JS__", json.dumps(admin_js))

        res = _run_node_json(driver)
        self.assertEqual(res["sanBackslash"], "")
        self.assertEqual(res["sanApiPath"], "")
        self.assertEqual(res["sanUploadsMounted"], "/directory/uploads/a.png")
        self.assertEqual(res["sanDirUploadsMounted"], "/directory/uploads/a.png")
        self.assertEqual(res["sanImgMounted"], "/directory/img/logo.png")
        self.assertEqual(res["sanUploadsRoot"], "/uploads/a.png")
        self.assertEqual(res["sanDirUploadsRoot"], "/directory/uploads/a.png")

        self.assertEqual(res["afterVerified"]["featured"], "0")
        self.assertIn("₦30,000", res["afterVerified"]["acceptText"])
        self.assertEqual(res["afterVerified"]["acceptClass"], "btn-approve")

        self.assertEqual(res["afterFeatured1w"]["featured"], "1")
        self.assertIn("₦35,000", res["afterFeatured1w"]["acceptText"])
        self.assertEqual(res["afterFeatured1w"]["acceptClass"], "btn-approve-featured")

        self.assertEqual(len(res["errorAlerts"]), 3)
        self.assertTrue(all("Simulated failure" in msg for msg in res["errorAlerts"]))


if __name__ == "__main__":
    unittest.main()
