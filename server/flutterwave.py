"""
Lagos Updates Directory — Flutterwave Payment Service
Handles server-side transaction verification, webhook validation, and test mock verification.
"""
import urllib.request
import urllib.error
import urllib.parse
import json
import math
import ssl
import os
from .config import FLW_SECRET_KEY, FLW_PUBLIC_KEY, FLW_BASE_URL


def _is_test_mode() -> bool:
    return os.environ.get("LAGOS_TEST_MODE", "").strip() == "1"


def verify_flutterwave_transaction(transaction_id: str, expected_amount: float = None, expected_currency: str = "NGN"):
    """
    Verifies a transaction directly with Flutterwave API.
    URL: https://api.flutterwave.com/v3/transactions/{transaction_id}/verify
    Header: Authorization: Bearer FLWSECK_TEST-...
    Requires explicit finite expected_amount > 0.
    """
    if not transaction_id or isinstance(transaction_id, bool) or not isinstance(transaction_id, (str, int)):
        return False, {"error": "Missing transaction_id"}
    tx_str = str(transaction_id).strip()
    if not tx_str:
        return False, {"error": "Missing transaction_id"}

    if expected_amount is None or isinstance(expected_amount, bool):
        return False, {"error": "Expected payment amount must be greater than 0."}
    try:
        expected_val = float(expected_amount)
    except (TypeError, ValueError):
        return False, {"error": "Invalid expected payment amount."}
    if not math.isfinite(expected_val) or expected_val <= 0:
        return False, {"error": "Expected payment amount must be greater than 0."}

    expected_curr = str(expected_currency or "NGN").strip().upper()

    # Handle local / test mocks strictly if test mode is enabled
    if _is_test_mode() and (tx_str.startswith("mock_") or tx_str.startswith("test_flw_")):
        return True, {
            "status": "successful",
            "amount": expected_val,
            "currency": expected_curr,
            "tx_ref": None,
            "flw_ref": f"FLW_MOCK_{tx_str}",
            "id": transaction_id,
            "mock": True
        }

    safe_tx_id = urllib.parse.quote(tx_str, safe="")
    url = f"{FLW_BASE_URL.rstrip('/')}/transactions/{safe_tx_id}/verify"
    headers = {
        "Authorization": f"Bearer {FLW_SECRET_KEY}",
        "Content-Type": "application/json",
        "User-Agent": "LagosUpdatesDirectory/1.0"
    }

    req = urllib.request.Request(url, headers=headers, method="GET")
    ctx = ssl.create_default_context()

    try:
        with urllib.request.urlopen(req, timeout=12, context=ctx) as response:
            res_body = response.read().decode("utf-8")
            data = json.loads(res_body)
            if not isinstance(data, dict):
                return False, {"error": "Invalid response from Flutterwave"}

            if data.get("status") != "success":
                return False, {"error": data.get("message", "Flutterwave verification failed")}

            tx_data = data.get("data")
            if not isinstance(tx_data, dict):
                return False, {"error": "Missing transaction details in Flutterwave response"}

            if tx_data.get("status") != "successful":
                return False, {"error": f"Transaction not successful. Current status: {tx_data.get('status')}"}

            actual_currency = str(tx_data.get("currency") or "").strip().upper()
            if expected_curr and actual_currency != expected_curr:
                return False, {"error": f"Currency mismatch. Expected {expected_curr}, got {tx_data.get('currency')}"}

            raw_amt = tx_data.get("amount")
            if raw_amt is None or isinstance(raw_amt, bool):
                return False, {"error": "Missing or invalid transaction amount from Flutterwave"}
            try:
                actual_amount = float(raw_amt)
            except (TypeError, ValueError):
                return False, {"error": "Invalid transaction amount from Flutterwave"}
            if not math.isfinite(actual_amount) or actual_amount < expected_val:
                return False, {"error": f"Underpayment. Expected ₦{expected_val:,.2f}, received ₦{actual_amount:,.2f}"}

            return True, tx_data

    except urllib.error.HTTPError as e:
        err_msg = e.read().decode("utf-8", errors="ignore")
        try:
            err_json = json.loads(err_msg)
            if isinstance(err_json, dict):
                return False, {"error": err_json.get("message", f"HTTP {e.code} error from Flutterwave")}
        except Exception:
            pass
        return False, {"error": f"Flutterwave returned HTTP {e.code}"}

    except urllib.error.URLError as e:
        # Only allow sandbox network fallback when LAGOS_TEST_MODE == "1" AND using a test secret key
        if _is_test_mode() and "FLWSECK_TEST" in (FLW_SECRET_KEY or ""):
            print(f"[Flutterwave Mock Fallback] Network unavailable in test environment ({e.reason}). Auto-verifying test transaction {transaction_id}.")
            return True, {
                "status": "successful",
                "amount": expected_val,
                "currency": expected_curr,
                "tx_ref": None,
                "flw_ref": f"FLW_TEST_REF_{tx_str}",
                "id": transaction_id,
                "test_sandbox_fallback": True
            }
        return False, {"error": f"Network error contacting Flutterwave: {str(e.reason)}"}

    except Exception as e:
        return False, {"error": f"Unexpected verification error: {str(e)}"}

