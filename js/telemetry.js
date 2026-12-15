/**
 * Lagos Updates Directory — PostHog Telemetry & Event Tracking
 * Tracks pageviews, user interactions, search queries, WhatsApp leads,
 * questionnaire conversion funnels, and vendor actions.
 */

// Shared subpath helper (idempotent across load orders)
if (typeof window !== 'undefined' && typeof window.appUrl !== 'function') {
  window.getAppBase = function getAppBase() {
    if (typeof window.__APP_BASE__ === 'string') {
      const raw = window.__APP_BASE__.trim().replace(/\/+$/, '');
      return raw && raw.startsWith('/') ? raw : '';
    }
    if (typeof document !== 'undefined') {
      const meta = document.querySelector('meta[name="app-base"]');
      if (meta) {
        const mVal = (meta.getAttribute('content') || '').trim().replace(/\/+$/, '');
        if (mVal) return mVal.startsWith('/') ? mVal : '/' + mVal;
      }
      const baseEl = document.querySelector('base[href]');
      if (baseEl) {
        try {
          const bPath = new URL(baseEl.getAttribute('href'), window.location.origin).pathname.replace(/\/+$/, '');
          if (bPath && bPath !== '/') return bPath;
        } catch (_) {}
      }
    }
    const pathname = (window.location && window.location.pathname) || '';
    const match = pathname.match(
      /^(\/directory)\/(?:$|index\.html|directory(?:\.html)?|listing(?:\.html)?|vendor(?:\.html)?|admin(?:\.html)?|api\/|css\/|js\/|img\/|uploads\/)/i
    );
    return match ? match[1] : '';
  };

  window.appUrl = function appUrl(path) {
    const base = window.getAppBase();
    if (!path) return base ? base + '/' : '/';
    const str = String(path).trim();
    if (/^(https?:|mailto:|tel:|data:|blob:|#)/i.test(str) || str.startsWith('//')) {
      return str;
    }
    const clean = str.replace(/^\.\//, '');
    const rel = clean.startsWith('/') ? clean : '/' + clean;
    if (!base) return rel;
    if (rel === '/') return base + '/';
    if (rel === base + '/' || rel.startsWith(base + '/')) return rel;
    return base + rel;
  };
}

function isValidPostHogKey(key) {
  return Boolean(key && typeof key === 'string' && key.trim() && key.trim() !== 'phc_PLACEHOLDER_KEY');
}

function isValidGaMeasurementId(id) {
  return Boolean(id && typeof id === 'string' && /^G-[A-Z0-9]{6,16}$/i.test(id.trim()));
}

function initGoogleAnalytics(measurementId) {
  if (!isValidGaMeasurementId(measurementId) || typeof window === 'undefined') return;
  const cleanId = measurementId.trim().toUpperCase();
  if (window.__gaInitializedId === cleanId) return;
  window.__gaInitializedId = cleanId;
  window.GA_MEASUREMENT_ID = cleanId;

  window.dataLayer = window.dataLayer || [];
  if (typeof window.gtag !== 'function') {
    window.gtag = function () { window.dataLayer.push(arguments); };
  }
  window.gtag('js', new Date());
  window.gtag('config', cleanId, { anonymize_ip: true });

  if (typeof document !== 'undefined' && !window.__gaScriptLoaded) {
    window.__gaScriptLoaded = true;
    var gaScript = document.createElement('script');
    gaScript.async = true;
    gaScript.src = 'https://www.googletagmanager.com/gtag/js?id=' + encodeURIComponent(cleanId);
    var firstScript = document.getElementsByTagName('script')[0];
    if (firstScript && firstScript.parentNode) {
      firstScript.parentNode.insertBefore(gaScript, firstScript);
    } else if (document.head) {
      document.head.appendChild(gaScript);
    }
  }
  console.log('[GA4] Initialized with Measurement ID:', cleanId);
}

window.setGoogleAnalyticsId = function (id) {
  if (!isValidGaMeasurementId(id)) return;
  const cleanId = id.trim().toUpperCase();
  if (typeof localStorage !== 'undefined') {
    localStorage.setItem('lagos_ga_id', cleanId);
  }
  initGoogleAnalytics(cleanId);
};

function normalizePostHogHost(host) {
  const fallback = 'https://us.i.posthog.com';
  if (!host || typeof host !== 'string') return fallback;
  const trimmed = host.trim().replace(/\/+$/, '');
  return /^https:\/\/(?:us|eu|app|us-assets|eu-assets)(?:\.i)?\.posthog\.com$/i.test(trimmed) ? trimmed : fallback;
}

function sanitizeTelemetryProps(obj) {
  if (!obj || typeof obj !== 'object') return {};
  const out = {};
  const sensitiveRe = /password|token|secret|passkey|authorization|id_token|access_token|email|phone|whatsapp/i;
  Object.keys(obj).forEach(k => {
    if (!sensitiveRe.test(k)) {
      out[k] = obj[k];
    }
  });
  return out;
}

// PostHog Configuration (Configured securely via /api/telemetry/config)
const savedKey = typeof localStorage !== 'undefined' ? localStorage.getItem('lagos_posthog_key') : null;
const savedHost = typeof localStorage !== 'undefined' ? localStorage.getItem('lagos_posthog_host') : null;

window.POSTHOG_CONFIG = {
  apiKey: window.POSTHOG_API_KEY || (isValidPostHogKey(savedKey) ? savedKey : ''),
  apiHost: normalizePostHogHost(window.POSTHOG_API_HOST || savedHost),
  enabled: true
};

// Initialize PostHog Web Snippet Stub
(function () {
  if (window.posthog) return;
  var ph = (window.posthog = []);
  ph._i = [];
  ph.init = function (apiKey, config, name) {
    function createStub(obj, method) {
      var parts = method.split('.');
      if (parts.length === 2) {
        if (!obj[parts[0]]) obj[parts[0]] = [];
        obj = obj[parts[0]];
        method = parts[1];
      }
      obj[method] = function () {
        obj.push([method].concat(Array.prototype.slice.call(arguments, 0)));
      };
    }
    var stubList = [
      'capture',
      'identify',
      'alias',
      'people.set',
      'people.set_once',
      'set_config',
      'register',
      'register_once',
      'unregister',
      'opt_out_capturing',
      'opt_in_capturing',
      'has_opted_out_capturing',
      'has_opted_in_capturing',
      'clear_opt_in_out_capturing',
      'reset',
      'isFeatureEnabled',
      'onFeatureFlags',
      'getFeatureFlag',
      'getFeatureFlagPayload',
      'reloadFeatureFlags',
      'group'
    ];
    for (var i = 0; i < stubList.length; i++) {
      createStub(ph, stubList[i]);
    }
    ph._i.push([apiKey, config, name]);
  };
  ph.__SV = 1;
})();

function loadPostHogScript(apiHost) {
  if (typeof document === 'undefined' || window.__posthogScriptLoaded) return;
  const safeHost = normalizePostHogHost(apiHost);
  window.__posthogScriptLoaded = true;
  var script = document.createElement('script');
  script.type = 'text/javascript';
  script.async = true;
  script.src = safeHost + '/static/array.js';
  var firstScript = document.getElementsByTagName('script')[0];
  if (firstScript && firstScript.parentNode) {
    firstScript.parentNode.insertBefore(script, firstScript);
  } else if (document.head) {
    document.head.appendChild(script);
  }
}

// Safely configure and initialize when a valid key is already known
if (window.posthog && isValidPostHogKey(window.POSTHOG_CONFIG.apiKey)) {
  loadPostHogScript(window.POSTHOG_CONFIG.apiHost);
  window.posthog.init(window.POSTHOG_CONFIG.apiKey, {
    api_host: window.POSTHOG_CONFIG.apiHost,
    autocapture: true,
    capture_pageview: true,
    capture_pageleave: true,
    session_recording: {
      maskAllInputs: true,
      maskInputOptions: { password: true }
    }
  });
  console.log('[PostHog] Initialized with live Project API Key.');
} else {
  console.info('[PostHog] Running in Dev/Preview mode. Events logged to console. To send to cloud, set window.POSTHOG_API_KEY or call setPostHogKey("your_key").');
}

// Auto-load telemetry config (PostHog + GA4) from backend environment if not hardcoded
const savedGaId = typeof localStorage !== 'undefined' ? localStorage.getItem('lagos_ga_id') : null;
const initialGaId = isValidGaMeasurementId(window.GA_MEASUREMENT_ID)
  ? window.GA_MEASUREMENT_ID
  : (isValidGaMeasurementId(savedGaId) ? savedGaId : '');
if (initialGaId) {
  initGoogleAnalytics(initialGaId);
}

if ((!isValidPostHogKey(window.POSTHOG_CONFIG.apiKey) || !initialGaId) && typeof fetch !== 'undefined') {
  const telemetryUrl = typeof window.appUrl === 'function' ? window.appUrl('/api/telemetry/config') : '/api/telemetry/config';
  fetch(telemetryUrl)
    .then(r => {
      if (!r.ok) return null;
      return r.json();
    })
    .then(data => {
      if (data && isValidPostHogKey(data.api_key) && window.setPostHogKey) {
        window.setPostHogKey(data.api_key, data.api_host);
      }
      if (data && isValidGaMeasurementId(data.ga_measurement_id)) {
        initGoogleAnalytics(data.ga_measurement_id);
      }
    })
    .catch(() => {});
}

/**
 * Runtime helper to configure API key directly from browser console
 */
window.setPostHogKey = function (key, host) {
  if (!isValidPostHogKey(key)) return;
  if (typeof localStorage !== 'undefined') {
    localStorage.setItem('lagos_posthog_key', key);
  }
  window.POSTHOG_CONFIG.apiKey = key;
  if (host) {
    const safeHost = normalizePostHogHost(host);
    if (typeof localStorage !== 'undefined') {
      localStorage.setItem('lagos_posthog_host', safeHost);
    }
    window.POSTHOG_CONFIG.apiHost = safeHost;
  }
  loadPostHogScript(window.POSTHOG_CONFIG.apiHost);
  if (window.posthog && typeof window.posthog.init === 'function') {
    window.posthog.init(key, {
      api_host: window.POSTHOG_CONFIG.apiHost,
      autocapture: true,
      capture_pageview: true,
      session_recording: { maskAllInputs: true, maskInputOptions: { password: true } }
    });
    console.log('[PostHog] Live key registered and initialized successfully on:', window.POSTHOG_CONFIG.apiHost);
  }
};

/**
 * Universal Event Tracker (Safe wrapper around posthog.capture)
 * @param {string} eventName
 * @param {object} properties
 */
window.trackEvent = function (eventName, properties) {
  const cleanProps = sanitizeTelemetryProps(properties);
  cleanProps.platform = 'lagos_updates_directory';
  cleanProps.timestamp = new Date().toISOString();
  cleanProps.page = (typeof document !== 'undefined' && document.body && document.body.dataset.page) ||
                    (typeof window !== 'undefined' && window.location && window.location.pathname) || '';

  // Always log sanitized event metadata to console in dev mode
  console.log(`[PostHog Track] 📊 ${eventName}:`, cleanProps);

  if (window.posthog && typeof window.posthog.capture === 'function' && isValidPostHogKey(window.POSTHOG_CONFIG.apiKey)) {
    try {
      window.posthog.capture(eventName, cleanProps);
    } catch (err) {
      console.warn('[PostHog] Capture error:', err);
    }
  }

  if (typeof window.gtag === 'function' && isValidGaMeasurementId(window.GA_MEASUREMENT_ID)) {
    try {
      window.gtag('event', eventName, cleanProps);
    } catch (err) {
      console.warn('[GA4] Event error:', err);
    }
  }
};

/**
 * Identify Vendor (associates events with vendor upon login)
 * @param {string} vendorId
 * @param {object} traits
 */
window.identifyVendor = function (vendorId, traits) {
  const cleanTraits = sanitizeTelemetryProps(traits);
  console.log('[PostHog Identify] 👤 Vendor identified.');
  if (window.posthog && typeof window.posthog.identify === 'function' && isValidPostHogKey(window.POSTHOG_CONFIG.apiKey)) {
    try {
      window.posthog.identify(vendorId, cleanTraits);
    } catch (err) {
      console.warn('[PostHog] Identify error:', err);
    }
  }
};
