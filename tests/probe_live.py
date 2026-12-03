import urllib.request
import urllib.error
import time
import ssl
import sys


def run_live_probe() -> int:
    ctx = ssl.create_default_context()

    targets = [
        ("Root Subpath", "https://lagosupdates.com/directory/"),
        ("Clean Route Index", "https://lagosupdates.com/directory/index"),
        ("HTML Route Index", "https://lagosupdates.com/directory/index.html"),
        ("Clean Route Directory", "https://lagosupdates.com/directory/directory"),
        ("HTML Route Directory", "https://lagosupdates.com/directory/directory.html"),
        ("Clean Route Listing", "https://lagosupdates.com/directory/listing"),
        ("HTML Route Listing", "https://lagosupdates.com/directory/listing.html"),
        ("Listing with Query Param", "https://lagosupdates.com/directory/listing.html?id=eko-hotel-and-suites"),
        ("Clean Route Vendor", "https://lagosupdates.com/directory/vendor"),
        ("HTML Route Vendor", "https://lagosupdates.com/directory/vendor.html"),
        ("Clean Route Admin", "https://lagosupdates.com/directory/admin"),
        ("HTML Route Admin", "https://lagosupdates.com/directory/admin.html"),
        ("CSS Stylesheet", "https://lagosupdates.com/directory/css/styles.css"),
        ("JS App", "https://lagosupdates.com/directory/js/app.js"),
        ("JS Auth", "https://lagosupdates.com/directory/js/auth.js"),
        ("JS Payments", "https://lagosupdates.com/directory/js/payments.js"),
        ("JS Telemetry", "https://lagosupdates.com/directory/js/telemetry.js"),
        ("Logo Image", "https://lagosupdates.com/directory/img/logo.png"),
        ("API Health", "https://lagosupdates.com/directory/api/health"),
        ("API Listings", "https://lagosupdates.com/directory/api/listings"),
        ("API Payments Config", "https://lagosupdates.com/directory/api/payments/config"),
        ("API Auth Config", "https://lagosupdates.com/directory/api/auth/config"),
        ("API Telemetry Config", "https://lagosupdates.com/directory/api/telemetry/config"),
        ("API Admin Metrics (No Auth)", "https://lagosupdates.com/directory/api/admin/metrics"),
        ("API Vendor Listings (No Auth)", "https://lagosupdates.com/directory/api/vendor/listings"),
        ("API Unknown Route (404 Check)", "https://lagosupdates.com/directory/api/unknown-xyz")
    ]

    print("=== LIVE PROBE: https://lagosupdates.com/directory/ ===")
    print(f"Testing {len(targets)} endpoints...\n")

    success_count = 0
    results = []

    for label, url in targets:
        start = time.time()
        req = urllib.request.Request(url, headers={"User-Agent": "LagosUpdatesQA/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=15, context=ctx) as resp:
                dur = time.time() - start
                body = resp.read()
                results.append((label, url, resp.status, dur, len(body), dict(resp.headers)))
                print(f"[STATUS {resp.status}] ({dur*1000:.0f}ms) [{len(body):,}B] {label} -> {url}")
                success_count += 1
        except urllib.error.HTTPError as e:
            dur = time.time() - start
            body = e.read()
            results.append((label, url, e.code, dur, len(body), dict(e.headers)))
            print(f"[STATUS {e.code}] ({dur*1000:.0f}ms) [{len(body):,}B] {label} -> {url}")
            success_count += 1
        except Exception as ex:
            dur = time.time() - start
            results.append((label, url, f"ERR: {type(ex).__name__}", dur, 0, {}))
            print(f"[FAILED] ({dur*1000:.0f}ms) {label} -> {url} : {ex}")

    # Also test Conditional Cache Header (If-Modified-Since) on CSS
    css_url = "https://lagosupdates.com/directory/css/styles.css"
    print(f"\n--- Testing Conditional Cache (If-Modified-Since) on {css_url} ---")
    req_cache = urllib.request.Request(css_url, headers={
        "User-Agent": "LagosUpdatesQA/1.0",
        "If-Modified-Since": "Wed, 25 Nov 2026 10:00:00 GMT"
    })
    try:
        with urllib.request.urlopen(req_cache, timeout=15, context=ctx) as resp:
            print(f"[CACHE TEST] Status: {resp.status} (Passenger stripped IMS so no 500 crash)")
    except urllib.error.HTTPError as e:
        print(f"[CACHE TEST] HTTP {e.code}")
    except Exception as ex:
        print(f"[CACHE TEST] Error: {ex}")

    print(f"\nTotal completed: {success_count}/{len(targets)}")
    return 0 if success_count == len(targets) else 1


if __name__ == "__main__":
    sys.exit(run_live_probe())
