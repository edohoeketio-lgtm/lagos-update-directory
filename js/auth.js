/* =========================================
   Lagos Updates Directory — auth.js
   Native Supabase & Vendor Authentication
   ========================================= */

(function () {
  'use strict';

  function getAppBase() {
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
    const pathname = (typeof window !== 'undefined' && window.location && window.location.pathname) || '';
    const match = pathname.match(
      /^(\/directory)\/(?:$|index\.html|directory(?:\.html)?|listing(?:\.html)?|vendor(?:\.html)?|admin(?:\.html)?|api\/|css\/|js\/|img\/|uploads\/)/i
    );
    return match ? match[1] : '';
  }

  function appUrl(path) {
    const base = getAppBase();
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
  }

  if (typeof window.getAppBase !== 'function') window.getAppBase = getAppBase;
  if (typeof window.appUrl !== 'function') window.appUrl = appUrl;

  const STORAGE_KEY_SESSION = 'lagos_session_token';
  const STORAGE_KEY_USER = 'lagos_auth_user';
  const STORAGE_KEY_VENDOR_TOKEN = 'lagos_vendor_token';
  const STORAGE_KEY_VENDOR_USER = 'lagos_vendor_user';
  const SUPABASE_AUTH_URL = 'https://wpfyfommvhopjvwdzjsf.supabase.co/auth/v1';

  let authListeners = [];
  let currentUser = null;

  try {
    const cached = localStorage.getItem(STORAGE_KEY_USER) || localStorage.getItem(STORAGE_KEY_VENDOR_USER);
    if (cached) currentUser = JSON.parse(cached);
  } catch (e) {
    currentUser = null;
  }

  function persistSession(token, userObj) {
    if (token) {
      localStorage.setItem(STORAGE_KEY_SESSION, token);
      localStorage.setItem(STORAGE_KEY_VENDOR_TOKEN, token);
    }
    if (userObj) {
      localStorage.setItem(STORAGE_KEY_USER, JSON.stringify(userObj));
      localStorage.setItem(STORAGE_KEY_VENDOR_USER, JSON.stringify(userObj));
      currentUser = userObj;
    }
  }

  function notifyAuthListeners() {
    authListeners.forEach(cb => {
      try { cb(currentUser); } catch (err) { console.error('[Auth Listener Error]:', err); }
    });
  }

  async function refreshUser() {
    const token = getToken();
    if (!token) return null;
    try {
      const res = await fetch(window.appUrl('/api/auth/me'), {
        headers: { 'Authorization': `Bearer ${token}` }
      });
      if (res.status === 401) {
        signOut(true);
        return null;
      }
      if (res.ok) {
        const data = await res.json().catch(() => ({}));
        if (data && data.user) {
          persistSession(null, data.user);
          notifyAuthListeners();
          return data.user;
        }
      }
      const vRes = await fetch(window.appUrl('/api/vendor/me'), {
        headers: { 'Authorization': `Bearer ${token}` }
      });
      if (vRes.status === 401) {
        signOut(true);
        return null;
      }
      if (vRes.ok) {
        const vData = await vRes.json().catch(() => ({}));
        if (vData && vData.vendor) {
          const u = {
            id: vData.vendor.id,
            email: vData.vendor.email,
            display_name: vData.vendor.business_name,
            has_vendor_profile: true,
            vendor_profile: vData.vendor
          };
          persistSession(null, u);
          notifyAuthListeners();
          return u;
        }
      }
    } catch (err) {
      console.warn('[Auth] Could not refresh user session:', err);
    }
    return currentUser;
  }

  // Handle Supabase OAuth callback token or error in URL hash/query
  function handleOAuthCallback() {
    const hash = window.location.hash || '';
    const search = window.location.search || '';
    const hashParams = hash.startsWith('#') ? new URLSearchParams(hash.substring(1)) : null;
    const searchParams = search ? new URLSearchParams(search) : null;

    const oauthErr = (hashParams && (hashParams.get('error_description') || hashParams.get('error'))) ||
                     (searchParams && (searchParams.get('error_description') || searchParams.get('error')));
    if (oauthErr) {
      console.warn('[Supabase OAuth Error]:', oauthErr);
      if (window.history && window.history.replaceState && hash.includes('error')) {
        window.history.replaceState(null, '', window.location.pathname + window.location.search);
      }
      return;
    }

    if (hash && hash.includes('access_token=')) {
      const accessToken = hashParams ? hashParams.get('access_token') : '';
      if (accessToken && accessToken.split('.').length >= 2) {
        try {
          const b64 = accessToken.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
          const padded = b64 + '='.repeat((4 - (b64.length % 4)) % 4);
          const payload = JSON.parse(atob(padded));
          if (payload && payload.exp && Date.now() / 1000 > Number(payload.exp)) {
            console.warn('[Supabase OAuth Callback]: Token expired.');
            if (window.history && window.history.replaceState) {
              window.history.replaceState(null, '', window.location.pathname + window.location.search);
            }
            return;
          }
          if (payload && payload.email) {
            const u = {
              id: payload.sub || '',
              email: payload.email,
              display_name: (payload.user_metadata && payload.user_metadata.full_name) || payload.email.split('@')[0],
              has_vendor_profile: false
            };
            persistSession(accessToken, u);
            notifyAuthListeners();
            if (window.history && window.history.replaceState) {
              window.history.replaceState(null, '', window.location.pathname + window.location.search);
            }
            // Exchange short-lived 1-hour Supabase JWT for a 30-day server session_token
            fetch(window.appUrl('/api/auth/verify'), {
              method: 'POST',
              headers: {
                'Content-Type': 'application/json',
                'Authorization': `Bearer ${accessToken}`
              },
              body: JSON.stringify({ id_token: accessToken })
            })
              .then(r => (r.ok ? r.json() : null))
              .then(vData => {
                if (vData && vData.session_token) {
                  persistSession(vData.session_token, vData.user || u);
                  notifyAuthListeners();
                } else {
                  refreshUser();
                }
              })
              .catch(() => refreshUser());
          }
        } catch (err) {
          console.warn('[Supabase OAuth Callback Error]:', err);
        }
      }
    }
  }

  async function signInWithGoogle(customRedirect) {
    const fallbackUrl = window.location.origin + window.appUrl('/');
    let targetUrl = fallbackUrl;
    if (!customRedirect) {
      targetUrl = window.location.href.split('#')[0];
    } else {
      try {
        const raw = String(customRedirect).trim();
        if (raw && !raw.startsWith('//')) {
          const resolved = /^https?:\/\//i.test(raw)
            ? new URL(raw)
            : new URL(window.appUrl(raw), window.location.origin);
          if (resolved.origin === window.location.origin && (resolved.protocol === 'http:' || resolved.protocol === 'https:')) {
            targetUrl = resolved.href.split('#')[0];
          }
        }
      } catch (_) {
        targetUrl = fallbackUrl;
      }
    }
    const redirectUrl = encodeURIComponent(targetUrl);
    window.location.href = `${SUPABASE_AUTH_URL}/authorize?provider=google&redirect_to=${redirectUrl}`;
  }

  async function signInWithEmail(email, password) {
    const res = await fetch(window.appUrl('/api/vendor/login'), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email, password })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || 'Login failed.');
    const u = {
      id: data.vendor.id,
      email: data.vendor.email,
      display_name: data.vendor.business_name,
      has_vendor_profile: true,
      vendor_profile: data.vendor
    };
    persistSession(data.token, u);
    notifyAuthListeners();
    return { success: true, session_token: data.token, user: u };
  }

  async function signUpWithEmail(emailOrPayload, password, displayName = '', whatsapp = '', rcNumber = '') {
    let payload;
    if (typeof emailOrPayload === 'object' && emailOrPayload !== null) {
      const email = String(emailOrPayload.email || '').trim().toLowerCase();
      payload = {
        business_name: String(emailOrPayload.business_name || emailOrPayload.display_name || (email ? email.split('@')[0] : '')).trim(),
        rc_number: String(emailOrPayload.rc_number || emailOrPayload.cac_number || '').trim(),
        email,
        whatsapp: String(emailOrPayload.whatsapp || '').trim(),
        password: emailOrPayload.password || ''
      };
    } else {
      const email = String(emailOrPayload || '').trim().toLowerCase();
      payload = {
        business_name: String(displayName || (email ? email.split('@')[0] : '')).trim(),
        rc_number: String(rcNumber || '').trim(),
        email,
        whatsapp: String(whatsapp || '').trim(),
        password: password || ''
      };
    }

    const res = await fetch(window.appUrl('/api/vendor/register'), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || 'Registration failed.');
    const u = {
      id: data.vendor.id,
      email: data.vendor.email,
      display_name: data.vendor.business_name,
      has_vendor_profile: true,
      vendor_profile: data.vendor
    };
    persistSession(data.token, u);
    notifyAuthListeners();
    return { success: true, session_token: data.token, user: u };
  }

  async function saveVendorProfile({ business_name, cac_number, rc_number, whatsapp }) {
    const token = getToken();
    if (!token) throw new Error('You must be signed in to set up a vendor profile.');

    const res = await fetch(window.appUrl('/api/vendor/profile'), {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Authorization': `Bearer ${token}`
      },
      body: JSON.stringify({
        business_name,
        cac_number: cac_number || rc_number || '',
        whatsapp
      })
    });

    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || 'Failed to save vendor profile.');

    if (currentUser) {
      currentUser.has_vendor_profile = true;
      currentUser.vendor_profile = data.vendor_profile;
      persistSession(null, currentUser);
      notifyAuthListeners();
    }
    return data;
  }

  function signOut(skipServerRevoke = false) {
    const token = getToken();
    localStorage.removeItem(STORAGE_KEY_SESSION);
    localStorage.removeItem(STORAGE_KEY_USER);
    localStorage.removeItem(STORAGE_KEY_VENDOR_TOKEN);
    localStorage.removeItem(STORAGE_KEY_VENDOR_USER);
    currentUser = null;
    notifyAuthListeners();
    if (token && !skipServerRevoke && typeof fetch === 'function') {
      try {
        fetch(window.appUrl('/api/auth/logout'), {
          method: 'POST',
          headers: { 'Authorization': `Bearer ${token}` }
        }).catch(() => {});
      } catch (_) {}
    }
  }

  function getToken() {
    return localStorage.getItem(STORAGE_KEY_SESSION) || localStorage.getItem(STORAGE_KEY_VENDOR_TOKEN) || '';
  }

  function getUser() {
    if (!currentUser) {
      try {
        const cached = localStorage.getItem(STORAGE_KEY_USER) || localStorage.getItem(STORAGE_KEY_VENDOR_USER);
        if (cached) currentUser = JSON.parse(cached);
      } catch (_) {}
    }
    return currentUser;
  }

  function onAuthStateChanged(cb) {
    if (typeof cb === 'function') {
      authListeners.push(cb);
      cb(currentUser);
    }
  }

  window.LagosAuth = {
    signInWithGoogle,
    signInWithEmail,
    signUpWithEmail,
    saveVendorProfile,
    signOut,
    refreshUser,
    getToken,
    getUser,
    onAuthStateChanged
  };

  // Run callback handler on load
  handleOAuthCallback();
})();
