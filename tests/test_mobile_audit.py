"""
Automated Mobile UI/UX and Layout Verification Test Suite.
Audits index.html, directory.html, listing.html, vendor.html, admin.html, and css/styles.css
across 375px (iPhone SE), 390px (iPhone 14/15/16), and 412px (Android) viewports.
"""
import unittest
import os
import re
from html.parser import HTMLParser
import io
from server.app import DirectoryAppHandler

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML_PAGES = ["index.html", "directory.html", "listing.html", "vendor.html", "admin.html"]
CSS_PATH = os.path.join(BASE_DIR, "css", "styles.css")

class HTMLTagValidator(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack = []
        self.errors = []
        self.void_elements = {
            "area", "base", "br", "col", "embed", "hr", "img", "input",
            "link", "meta", "param", "source", "track", "wbr"
        }
        self.ids = set()
        self.duplicate_ids = []
        self.inputs = []
        self.buttons = []
        self.links = []

    def handle_starttag(self, tag, attrs):
        attr_dict = dict(attrs)
        element_id = attr_dict.get("id")
        if element_id:
            if element_id in self.ids:
                self.duplicate_ids.append(element_id)
            else:
                self.ids.add(element_id)

        if tag == "input":
            self.inputs.append(attr_dict)
        elif tag == "button":
            self.buttons.append(attr_dict)
        elif tag == "a":
            self.links.append(attr_dict)

        if tag.lower() not in self.void_elements:
            self.stack.append(tag.lower())

    def handle_endtag(self, tag):
        tag_lower = tag.lower()
        if tag_lower in self.void_elements:
            return
        if not self.stack:
            self.errors.append(f"Unexpected closing tag </{tag}> with empty stack")
            return
        if self.stack[-1] == tag_lower:
            self.stack.pop()
        else:
            # Check if tag is in stack
            if tag_lower in self.stack:
                while self.stack and self.stack[-1] != tag_lower:
                    popped = self.stack.pop()
                    self.errors.append(f"Unclosed tag <{popped}> before </{tag_lower}>")
                if self.stack:
                    self.stack.pop()
            else:
                self.errors.append(f"Mismatched closing tag </{tag_lower}>, expected </{self.stack[-1]}>")


class TestMobileLayoutAndUX(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        with open(CSS_PATH, "r", encoding="utf-8") as f:
            cls.css_content = f.read()

    def test_viewport_meta_tags(self):
        """All pages must declare width=device-width, initial-scale=1.0."""
        for page in HTML_PAGES:
            page_path = os.path.join(BASE_DIR, page)
            with open(page_path, "r", encoding="utf-8") as f:
                content = f.read()
            m = re.search(r"<meta\s+name=[\"\x27]viewport[\"\x27]\s+content=[\"\x27]([^\"\x27]+)[\"\x27]", content, re.IGNORECASE)
            self.assertIsNotNone(m, f"{page} is missing <meta name='viewport'>")
            viewport_val = m.group(1)
            self.assertIn("width=device-width", viewport_val, f"{page} viewport missing width=device-width")
            self.assertIn("initial-scale=1", viewport_val, f"{page} viewport missing initial-scale=1")

    def test_html_tag_balance_and_structure(self):
        """All HTML pages must be well-formed with no unclosed tags or structural leaks."""
        for page in HTML_PAGES:
            page_path = os.path.join(BASE_DIR, page)
            with open(page_path, "r", encoding="utf-8") as f:
                content = f.read()
            parser = HTMLTagValidator()
            parser.feed(content)
            self.assertEqual(len(parser.errors), 0, f"HTML structure errors in {page}: {parser.errors}")
            self.assertEqual(len(parser.stack), 0, f"Unclosed tags in {page}: {parser.stack}")

    def test_css_overflow_x_protection(self):
        """Global CSS must enforce overflow-x: hidden on html and body across mobile viewports."""
        self.assertIn("overflow-x: hidden", self.css_content)
        # Check that mobile media queries (<= 768px, <= 640px, <= 480px) enforce max-width: 100vw or 100%
        media_768 = re.search(r"@media\s*\(\s*max-width:\s*768px\s*\)\s*\{([^}]+html,\s*body[^}]+)\}", self.css_content)
        self.assertIsNotNone(media_768, "Missing @media (max-width: 768px) html, body overflow rules")
        self.assertIn("overflow-x: hidden", media_768.group(1))

    def test_mobile_input_font_sizes_prevent_ios_zoom(self):
        """All mobile input and select fields must have font-size >= 16px to prevent iOS Safari auto-zoom."""
        # Check in styles.css for mobile input rules
        # Look specifically in @media (max-width: 768px) and (max-width: 480px)
        mobile_queries = re.findall(r"@media\s*\([^{]+\)\s*\{(.*?)\n\}", self.css_content, re.DOTALL)
        self.assertGreater(len(mobile_queries), 0)

        # Check .capsule-input font-size on mobile
        capsule_inputs = re.findall(r"\.capsule-input\s*\{([^}]+)\}", self.css_content)
        for block in capsule_inputs:
            m = re.search(r"font-size:\s*(\d+)px", block)
            if m:
                size = int(m.group(1))
                # For mobile blocks (which use !important), size must be >= 16
                if "!important" in block:
                    self.assertGreaterEqual(size, 16, f"Mobile .capsule-input font-size {size}px is < 16px (triggers iOS zoom)")

    def test_touch_target_dimensions_in_css(self):
        """Touch targets on mobile (buttons, action links, tab items) must have min 40px-48px height/width."""
        # Check nav buttons
        self.assertIn(".nav-cta-btn", self.css_content)
        # Check category item
        self.assertIn(".cat-item", self.css_content)
        # Check modal close button
        self.assertIn(".modal-close-btn", self.css_content)
        
        # Verify min-height or min-width on key mobile elements
        self.assertRegex(self.css_content, r"\.nav-cta-btn[^{]*\{[^}]*min-height:\s*4[0-9]px")
        self.assertRegex(self.css_content, r"\.nav-action-link[^{]*\{[^}]*min-height:\s*4[0-9]px")
        self.assertRegex(self.css_content, r"\.modal-close-btn[^{]*\{[^}]*min-height:\s*44px")

    def test_mobile_viewports_fit(self):
        """Audit HTML pages for hardcoded fixed widths > 320px in inline styles that could cause overflow."""
        # Test 375px (iPhone SE), 390px (iPhone 14/15/16), 412px (Android)
        # Check for any inline styles with width > 320px without max-width
        fixed_width_pattern = re.compile(r"style=[\"\x27][^\"\x27]*width:\s*([4-9]\d{2,}|[1-9]\d{3,})px[^\"\x27]*[\"\x27]")
        for page in HTML_PAGES:
            page_path = os.path.join(BASE_DIR, page)
            with open(page_path, "r", encoding="utf-8") as f:
                content = f.read()
            matches = fixed_width_pattern.findall(content)
            # If any matched, ensure max-width: 100% or max-width: 90% is also present in that style attribute
            for m_style in re.finditer(r"style=[\"\x27]([^\"\x27]*width:\s*([4-9]\d{2,}|[1-9]\d{3,})px[^\"\x27]*)[\"\x27]", content):
                style_str = m_style.group(1)
                self.assertIn("max-width", style_str, f"Found hardcoded width without max-width in {page}: {style_str}")

    def test_static_asset_serving_and_endpoints(self):
        """Verify the server serves all HTML pages, CSS, and API endpoints without error."""
        class MockServer:
            pass

        class InMemHandler(DirectoryAppHandler):
            def __init__(self, method: str, path: str):
                self.directory = BASE_DIR
                self.rfile = io.BytesIO(b"")
                self.wfile = io.BytesIO()
                self.command = method
                self.path = path
                self.request_version = "HTTP/1.1"
                self.requestline = f"{method} {path} HTTP/1.1"
                self.headers = {"Content-Length": "0"}
                self.client_address = ("127.0.0.1", 54321)
                self.server = MockServer()
                self.close_connection = False

            def handle_request(self):
                if self.command == "GET":
                    self.do_GET()

            def get_response(self):
                self.wfile.seek(0)
                raw = self.wfile.read()
                parts = raw.split(b"\r\n\r\n", 1)
                header_lines = parts[0].decode("latin1").split("\r\n")
                status_line = header_lines[0]
                status_code = int(status_line.split(" ")[1])
                headers = {}
                for line in header_lines[1:]:
                    if ": " in line:
                        k, v = line.split(": ", 1)
                        headers[k.lower()] = v
                body = parts[1] if len(parts) > 1 else b""
                return status_code, headers, body

        endpoints_to_test = [
            ("/", 200, "text/html"),
            ("/index.html", 200, "text/html"),
            ("/directory.html", 200, "text/html"),
            ("/listing.html?slug=lagos-marina-yacht-club-10", 200, "text/html"),
            ("/vendor.html", 200, "text/html"),
            ("/admin.html", 200, "text/html"),
            ("/css/styles.css", 200, "text/css"),
            ("/api/listings", 200, "application/json"),
            ("/api/health", 200, "application/json"),
        ]

        for path, exp_code, exp_type in endpoints_to_test:
            handler = InMemHandler("GET", path)
            handler.handle_request()
            code, hdrs, body = handler.get_response()
            self.assertEqual(code, exp_code, f"Failed on endpoint {path}: got {code}, expected {exp_code}")
            content_type = hdrs.get("content-type", "")
            self.assertIn(exp_type, content_type, f"Content-Type mismatch on {path}: got {content_type}, expected {exp_type}")
            self.assertGreater(len(body), 0, f"Empty body returned on {path}")

    def test_mobile_review_drawer_contrast_and_hygiene(self):
        """Verify that the mobile review drawer in listing.html has clean contrast and no duplicate headers."""
        listing_path = os.path.join(BASE_DIR, "listing.html")
        with open(listing_path, "r", encoding="utf-8") as f:
            content = f.read()

        # 1. Drawer background on mobile must be clean white (#FFFFFF), not dark navy
        self.assertIn("background: #FFFFFF !important", content)
        self.assertNotIn("background: #111827 !important", content, "Mobile review drawer must not have dark navy background")

        # 2. Duplicate desktop heading & icon must be hidden in drawer on mobile
        self.assertIn(".drawer-body .review-coming-soon-icon", content)
        self.assertIn(".drawer-body .desktop-only-title", content)
        self.assertIn("display: none !important", content)

        # 3. Input element must have >= 16px font-size to prevent iOS Safari auto-zoom
        self.assertIn("font-size: 16px !important", content)

    def test_listing_tag_contrast_and_hygiene(self):
        """Verify that tags on listing.html have high contrast and no washed-out yellow-on-white text."""
        listing_path = os.path.join(BASE_DIR, "listing.html")
        with open(listing_path, "r", encoding="utf-8") as f:
            content = f.read()

        # Find .listing-rating-pill rule
        m = re.search(r"\.listing-rating-pill\s*\{([^}]+)\}", content)
        self.assertIsNotNone(m, ".listing-rating-pill rule not found")
        pill_css = m.group(1)

        # Rating pill must NOT have unreadable yellow text on faint yellow/white
        self.assertNotIn("color: var(--yellow)", pill_css, "Rating pill must not use yellow text")
        self.assertIn("color: #111827", pill_css, "Rating pill must use high-contrast dark text")
        self.assertIn("background: #FFD400", pill_css, "Rating pill must use solid brand yellow background")

    def test_google_drive_input_removed(self):
        """Verify Google Drive input is removed from business listing modal in index.html."""
        index_path = os.path.join(BASE_DIR, "index.html")
        with open(index_path, "r", encoding="utf-8") as f:
            content = f.read()
        self.assertNotIn("form-drive-link", content, "Google Drive link input should be removed from business listing modal")

    def test_dummy_prices_populated(self):
        """Verify all listings have realistic dummy prices instead of repeating naira symbols."""
        import json
        json_path = os.path.join(BASE_DIR, "data", "listings.json")
        with open(json_path, "r", encoding="utf-8") as f:
            listings = json.load(f)
        for l in listings:
            price = l.get("priceRange", "")
            self.assertFalse(re.fullmatch(r"₦+", price), f"Listing {l['name']} has repeating naira symbol: {price}")
            self.assertTrue(bool(re.search(r"\d", price)), f"Listing {l['name']} missing numeric dummy price: {price}")

    def test_vendor_onboarding_and_cac_enforcement(self):
        """Verify that vendor account gate and CAC RC number fields are present in listing modal & vendor portal."""
        index_path = os.path.join(BASE_DIR, "index.html")
        with open(index_path, "r", encoding="utf-8") as f:
            index_content = f.read()

        self.assertIn("modal-step-auth", index_content, "Vendor authentication gate step missing from listing modal")
        self.assertIn("form-rc-number", index_content, "CAC RC/BN number field missing from listing modal Step 1")
        self.assertIn("auth-rc-number", index_content, "CAC RC/BN number field missing from modal auth gate")

        vendor_path = os.path.join(BASE_DIR, "vendor.html")
        with open(vendor_path, "r", encoding="utf-8") as f:
            vendor_content = f.read()
        self.assertIn("reg-rc", vendor_content, "CAC registration input missing from vendor registration form")

    def test_admin_and_vendor_rejection_ui(self):
        """Verify CAC portal verify link and vendor rejected submission banner."""
        admin_path = os.path.join(BASE_DIR, "admin.html")
        with open(admin_path, "r", encoding="utf-8") as f:
            admin_content = f.read()
        self.assertIn("search.cac.gov.ng", admin_content, "Admin dashboard missing CAC verification portal link")

        vendor_path = os.path.join(BASE_DIR, "vendor.html")
        with open(vendor_path, "r", encoding="utf-8") as f:
            vendor_content = f.read()
        self.assertIn("Application Not Approved", vendor_content, "Vendor portal missing immediate rejection status banner")

    def test_carousel_markup_and_css(self):
        """Verify that swipeable carousel elements and CSS scroll-snap rules are present in listing.html and styles.css."""
        listing_path = os.path.join(BASE_DIR, "listing.html")
        with open(listing_path, "r", encoding="utf-8") as f:
            content = f.read()

        self.assertIn("listing-carousel-track", content, "listing.html missing carousel track element")
        self.assertIn("carousel-prev", content, "listing.html missing carousel previous button")
        self.assertIn("carousel-next", content, "listing.html missing carousel next button")
        self.assertIn("carousel-dots", content, "listing.html missing carousel dots container")
        self.assertIn("carousel-counter", content, "listing.html missing carousel counter container")
        self.assertIn("scroll-snap-type: x mandatory", content, "listing.html missing CSS scroll-snap rule")

        # Also check card carousel styles in styles.css
        styles_path = os.path.join(BASE_DIR, "css", "styles.css")
        with open(styles_path, "r", encoding="utf-8") as f:
            styles_content = f.read()
        self.assertIn(".card-carousel-track", styles_content, "styles.css missing .card-carousel-track")
        self.assertIn(".card-carousel-btn", styles_content, "styles.css missing .card-carousel-btn")

    def test_create_account_button_centered(self):
        """Verify that the Create Account & Continue button is centered in index.html."""
        index_path = os.path.join(BASE_DIR, "index.html")
        with open(index_path, "r", encoding="utf-8") as f:
            index_content = f.read()

        # Find button with id btn-auth-register
        m = re.search(r'<button[^>]+id="btn-auth-register"[^>]*>', index_content)
        self.assertIsNotNone(m, "btn-auth-register not found in index.html")
        btn_tag = m.group(0)
        self.assertIn("justify-content:center", btn_tag.replace(" ", ""), "btn-auth-register must be centered")

    def test_listings_have_photos_array(self):
        """Verify all listings in data/listings.json have multiple photos populated."""
        import json
        json_path = os.path.join(BASE_DIR, "data", "listings.json")
        with open(json_path, "r", encoding="utf-8") as f:
            listings = json.load(f)
        for l in listings:
            self.assertIn("photos", l, f"Listing {l['name']} missing photos array")
            self.assertGreaterEqual(len(l["photos"]), 1, f"Listing {l['name']} photos array is empty")

    def test_app_base_and_theme_color_meta_tags(self):
        """All 5 HTML pages must declare <meta name='app-base'> and <meta name='theme-color' content='#FFFFFF'>."""
        for page in HTML_PAGES:
            page_path = os.path.join(BASE_DIR, page)
            with open(page_path, "r", encoding="utf-8") as f:
                content = f.read()
            self.assertRegex(
                content,
                r'<meta\s+name=["\']app-base["\']\s+content=["\'][^"\']*["\']',
                f"{page} missing <meta name='app-base'>",
            )
            self.assertRegex(
                content,
                r'<meta\s+name=["\']theme-color["\']\s+content=["\']#FFFFFF["\']',
                f"{page} missing <meta name='theme-color' content='#FFFFFF'>",
            )

    def test_no_duplicate_html_ids(self):
        """All 5 HTML pages must have zero duplicate static HTML element IDs."""
        for page in HTML_PAGES:
            page_path = os.path.join(BASE_DIR, page)
            with open(page_path, "r", encoding="utf-8") as f:
                content = f.read()
            parser = HTMLTagValidator()
            parser.feed(content)
            self.assertEqual(len(parser.duplicate_ids), 0, f"Duplicate IDs in {page}: {parser.duplicate_ids}")

    def test_m5_portal_security_and_contracts(self):
        """Verify vendor.html and admin.html implement XSS guards, event delegation, subpath appUrl, and M5 controls."""
        vendor_path = os.path.join(BASE_DIR, "vendor.html")
        admin_path = os.path.join(BASE_DIR, "admin.html")
        with open(vendor_path, "r", encoding="utf-8") as f:
            vendor_html = f.read()
        with open(admin_path, "r", encoding="utf-8") as f:
            admin_html = f.read()

        for name, html in (("vendor.html", vendor_html), ("admin.html", admin_html)):
            self.assertRegex(html, r"function\s+escapeHtml\b", f"{name} missing function escapeHtml")
            self.assertRegex(html, r"function\s+sanitizeUrl\b", f"{name} missing function sanitizeUrl")
            self.assertIn("appUrl", html, f"{name} missing appUrl subpath helper")
            self.assertNotRegex(html, r'onclick="[^"]*\$\{', f"{name} must not interpolate template values in inline onclick")

        self.assertIn("paymentSucceeded", vendor_html)
        self.assertIn("ensurePaymentConfig", vendor_html)
        self.assertIn("isPaused", vendor_html)
        self.assertNotIn('onclick="openBoostModal(', vendor_html)

        m_unlock = re.search(
            r"function\s+(?:checkAdminAuth|unlockAdmin)\b[\s\S]*?(?=\n\s*(?:async\s+)?function\s+(?:lockAdmin|adminFetch|switchAdminTab)\b)",
            admin_html,
        )
        self.assertIsNotNone(m_unlock, "admin.html missing checkAdminAuth/unlockAdmin section")
        self.assertIn("loadLiveListings()", m_unlock.group(0))
        self.assertIn("toggle-active", admin_html)
        self.assertIn("/api/admin/offers/send", admin_html)

    def test_m5_portal_mobile_input_zoom_and_touch_targets(self):
        """Verify vendor.html and admin.html enforce 16px mobile input font-size and >= 44px touch targets."""
        for page in ("vendor.html", "admin.html"):
            page_path = os.path.join(BASE_DIR, page)
            with open(page_path, "r", encoding="utf-8") as f:
                content = f.read()
            self.assertIn("font-size: 16px !important", content, f"{page} missing 16px mobile input zoom protection")
            self.assertRegex(content, r"min-height:\s*4[4-9]px", f"{page} missing >= 44px mobile touch targets")


if __name__ == '__main__':
    unittest.main()
