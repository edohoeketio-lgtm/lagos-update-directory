/**
 * Lagos Updates Directory — Flutterwave Payment Integration
 * Seamless card, USSD, and bank transfer checkout via Flutterwave Inline SDK.
 */

window.FLW_PAYMENT_CONFIG = {
  publicKey: '',
  currency: 'NGN',
  plans: null,
  boosts: null,
  renewal: null,
  loaded: false
};

const DEFAULT_PRICING_FALLBACK = {
  plans: {
    verified:    { label: 'Standard Verified Listing', amount: 30000,  active_days: 30, featured_days: 0,  promoted: false },
    featured_1w: { label: '1-Week Featured',           amount: 35000,  active_days: 30, featured_days: 7,  promoted: true },
    featured_2w: { label: '2-Week Featured',           amount: 60000,  active_days: 30, featured_days: 14, promoted: true },
    featured:    { label: '1-Month Featured',          amount: 100000, active_days: 30, featured_days: 30, promoted: true }
  },
  boosts: {
    '1_week':  { label: '1-Week Featured Boost',  amount: 35000,  days: 7 },
    '2_weeks': { label: '2-Week Featured Boost',  amount: 60000,  days: 14 },
    '1_month': { label: '1-Month Featured Boost', amount: 100000, days: 30 }
  },
  renewal: {
    '1_month': { label: 'Monthly Listing Renewal', amount: 30000, days: 30 }
  }
};

function resolvePaymentUrl(path) {
  return typeof window.appUrl === 'function' ? window.appUrl(path) : path;
}

function getPaymentAuthToken() {
  if (window.LagosAuth && typeof window.LagosAuth.getToken === 'function') {
    const t = window.LagosAuth.getToken();
    if (t) return t;
  }
  try {
    return localStorage.getItem('lagos_session_token') || localStorage.getItem('lagos_vendor_token') || '';
  } catch (_) {
    return '';
  }
}

let _configPromise = null;

window.ensurePaymentConfig = async function (forceRefresh = false) {
  if (window.FLW_PAYMENT_CONFIG.loaded && !forceRefresh) {
    return window.FLW_PAYMENT_CONFIG;
  }
  if (_configPromise && !forceRefresh) {
    return _configPromise;
  }
  _configPromise = (async () => {
    try {
      const res = await fetch(resolvePaymentUrl('/api/payments/config'));
      if (!res.ok) {
        _configPromise = null;
        return window.FLW_PAYMENT_CONFIG;
      }
      const data = await res.json().catch(() => ({}));
      if (typeof data.public_key === 'string') {
        window.FLW_PAYMENT_CONFIG.publicKey = data.public_key.trim();
      }
      if (data.currency) {
        window.FLW_PAYMENT_CONFIG.currency = data.currency;
      }
      if (data.plans && typeof data.plans === 'object') {
        window.FLW_PAYMENT_CONFIG.plans = data.plans;
      }
      if (data.boosts && typeof data.boosts === 'object') {
        window.FLW_PAYMENT_CONFIG.boosts = data.boosts;
      }
      if (data.renewal && typeof data.renewal === 'object') {
        window.FLW_PAYMENT_CONFIG.renewal = data.renewal;
      }
      window.FLW_PAYMENT_CONFIG.loaded = true;
      return window.FLW_PAYMENT_CONFIG;
    } catch (_) {
      _configPromise = null;
      return window.FLW_PAYMENT_CONFIG;
    }
  })();
  return _configPromise;
};

window.getPaymentPricing = async function () {
  const cfg = await window.ensurePaymentConfig();
  return {
    plans: cfg.plans || DEFAULT_PRICING_FALLBACK.plans,
    boosts: cfg.boosts || DEFAULT_PRICING_FALLBACK.boosts,
    renewal: cfg.renewal || DEFAULT_PRICING_FALLBACK.renewal
  };
};

// Kick off eager config fetch on load
window.ensurePaymentConfig();

/**
 * Universal Flutterwave Checkout Trigger
 * @param {Object} options
 * @param {number} options.amount - Amount in NGN
 * @param {string} options.title - Modal title (e.g. "Lagos Updates Directory")
 * @param {string} options.description - Item description (e.g. "1-Week Featured Boost")
 * @param {string} options.paymentType - 'submission' | 'boost' | 'renewal'
 * @param {string} options.targetId - submission_id or listing_id
 * @param {Object} options.customer - { email, name, phone }
 * @param {Object} options.metadata - Extra details (e.g. { duration: '1_week', days: 7 })
 * @param {Function} options.onSuccess - Callback on verified success
 * @param {Function} options.onError - Callback on failure
 * @param {Function} options.onClose - Callback on modal close
 */
window.payWithFlutterwave = async function (options = {}) {
  await window.ensurePaymentConfig();

  const paymentType = options.paymentType || 'submission';
  const targetId = options.targetId || '';
  const customer = options.customer || {};
  let metadata = options.metadata ? { ...options.metadata } : {};
  let amount = Number(options.amount) || 0;
  let currency = window.FLW_PAYMENT_CONFIG.currency || 'NGN';
  let txRef = 'LU-' + paymentType.toUpperCase() + '-' + Date.now() + '-' + Math.floor(Math.random() * 10000);

  if (typeof window.FlutterwaveCheckout !== 'function') {
    alert('Flutterwave payment engine is loading. Please check your internet connection and try again.');
    if (typeof options.onError === 'function') {
      options.onError(new Error('FlutterwaveCheckout not loaded'));
    }
    return;
  }

  if (!window.FLW_PAYMENT_CONFIG.publicKey) {
    const cfgErr = new Error('Payment gateway not configured');
    if (typeof options.onError === 'function') {
      options.onError(cfgErr);
    } else {
      alert('Payment gateway is not configured yet. Please contact support.');
    }
    return;
  }

  const authToken = getPaymentAuthToken();

  // Create authoritative server-side payment intent (with pre-M3 404/405 fallback)
  try {
    const intentHeaders = { 'Content-Type': 'application/json' };
    if (authToken) intentHeaders['Authorization'] = `Bearer ${authToken}`;
    const intentRes = await fetch(resolvePaymentUrl('/api/payments/intent'), {
      method: 'POST',
      headers: intentHeaders,
      body: JSON.stringify({
        payment_type: paymentType,
        target_id: targetId,
        duration: metadata.duration || metadata.period || undefined,
        metadata
      })
    });
    const intentData = await intentRes.json().catch(() => ({}));

    if (intentRes.ok && intentData.tx_ref) {
      txRef = intentData.tx_ref;
      if (intentData.amount !== undefined && intentData.amount !== null) {
        amount = Number(intentData.amount);
      }
      if (intentData.currency) {
        currency = intentData.currency;
      }
      if (intentData.metadata && typeof intentData.metadata === 'object') {
        metadata = intentData.metadata;
      }
    } else if ((intentRes.status === 404 && intentData && intentData.error === 'Endpoint not found.') || intentRes.status === 405) {
      // Pre-M3 compatibility fallback
    } else {
      const intentErr = new Error((intentData && intentData.error) || 'Unable to initialize payment');
      if (typeof options.onError === 'function') {
        options.onError(intentErr);
      } else {
        alert(intentErr.message);
      }
      return;
    }
  } catch (err) {
    const netErr = new Error('Network error initializing payment. Please try again.');
    if (typeof options.onError === 'function') {
      options.onError(netErr);
    } else {
      alert(netErr.message);
    }
    return;
  }

  // Telemetry: Payment initiated
  if (typeof window.trackEvent === 'function') {
    window.trackEvent('flutterwave_checkout_initiated', {
      payment_type: paymentType,
      target_id: targetId,
      amount: amount,
      currency: currency,
      tx_ref: txRef
    });
  }

  window.FlutterwaveCheckout({
    public_key: window.FLW_PAYMENT_CONFIG.publicKey,
    tx_ref: txRef,
    amount: amount,
    currency: currency,
    payment_options: 'card,banktransfer,ussd,account',
    customer: {
      email: customer.email || 'customer@lagosupdates.com',
      phone_number: customer.phone || '',
      name: customer.name || 'Lagos Updates Patron'
    },
    customizations: {
      title: options.title || 'Lagos Updates Directory',
      description: options.description || 'Verified Placement & Visibility Boost',
      logo: window.location.origin + resolvePaymentUrl('/img/logo.png')
    },
    callback: async function (response) {
      console.log('[Flutterwave] Callback response received:', response && (response.status || response.tx_ref));

      // Verify on backend
      try {
        const verifyHeaders = { 'Content-Type': 'application/json' };
        const latestToken = getPaymentAuthToken() || authToken;
        if (latestToken) verifyHeaders['Authorization'] = `Bearer ${latestToken}`;

        const verifyRes = await fetch(resolvePaymentUrl('/api/payments/verify'), {
          method: 'POST',
          headers: verifyHeaders,
          body: JSON.stringify({
            transaction_id: response.transaction_id || response.id,
            tx_ref: response.tx_ref || txRef,
            flw_ref: response.flw_ref,
            payment_type: paymentType,
            target_id: targetId,
            expected_amount: amount,
            customer: customer,
            metadata: metadata
          })
        });

        const verifyData = await verifyRes.json().catch(() => ({}));

        if (verifyRes.ok && verifyData.success) {
          if (typeof window.trackEvent === 'function') {
            window.trackEvent('flutterwave_payment_verified', {
              payment_type: paymentType,
              target_id: targetId,
              amount: amount,
              tx_ref: txRef,
              transaction_id: response.transaction_id || response.id
            });
          }

          if (typeof options.onSuccess === 'function') {
            options.onSuccess(verifyData);
          }
        } else {
          const err = new Error(verifyData.error || 'Server verification failed');
          if (typeof options.onError === 'function') {
            options.onError(err);
          } else {
            alert('Payment received but verification flagged an issue: ' + (verifyData.error || 'Please contact support.'));
          }
        }
      } catch (err) {
        console.error('[Payment Verification Error]', err);
        if (typeof options.onError === 'function') {
          options.onError(err);
        } else {
          alert('Network issue verifying your transaction. Our team has recorded your reference: ' + txRef);
        }
      }
    },
    onclose: function () {
      if (typeof window.trackEvent === 'function') {
        window.trackEvent('flutterwave_checkout_dismissed', {
          payment_type: paymentType,
          target_id: targetId,
          amount: amount,
          tx_ref: txRef
        });
      }
      if (typeof options.onClose === 'function') {
        options.onClose();
      }
    }
  });
};
