/* =========================================
   Lagos Updates Directory — app.js
   Frontend Client & Questionnaire Controller
   Clean Architecture with Production API Integration
   ========================================= */

function safeAppUrl(path) {
  return typeof window.appUrl === 'function' ? window.appUrl(path) : path;
}

function decodeHtmlEntities(str) {
  if (!str && str !== 0) return '';
  return String(str)
    .replace(/&#x27;|&#39;/gi, "'")
    .replace(/&quot;/gi, '"')
    .replace(/&gt;/gi, '>')
    .replace(/&lt;/gi, '<')
    .replace(/&amp;/gi, '&');
}

function escapeHtml(str) {
  if (!str && str !== 0) return '';
  return decodeHtmlEntities(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function sanitizeUrl(url) {
  if (!url || typeof url !== 'string') return '';
  const trimmed = url.trim();
  if (!trimmed) return '';
  if (/^https?:\/\//i.test(trimmed)) return trimmed;
  if (trimmed.startsWith('/') && !trimmed.startsWith('//')) return safeAppUrl(trimmed);
  if (/^(?:img|uploads)\//i.test(trimmed)) return safeAppUrl('/' + trimmed);
  return '';
}

function sanitizeDataImageUrl(url) {
  if (!url || typeof url !== 'string') return '';
  const trimmed = url.trim();
  return /^data:image\/(?:jpeg|jpg|png|webp);base64,[a-z0-9+/=]+$/i.test(trimmed) ? trimmed : '';
}

const CATEGORY_META = {
  hotel:               { label: 'Hotels',            emoji: '🏨' },
  apartment:           { label: 'Apartments',        emoji: '🏢' },
  restaurant:          { label: 'Restaurants',       emoji: '🍽️' },
  lounge:              { label: 'Lounges',           emoji: '🥂' },
  'private-chef':      { label: 'Private Chefs',     emoji: '🧑‍🍳' },
  'personal-security': { label: 'Personal Security', emoji: '🛡️' },
  service:             { label: 'Services',          emoji: '🔧' },
  'airport-pickup':    { label: 'Airport Pickups',   emoji: '✈️' }
};

function formatCategoryMeta(category) {
  if (category && CATEGORY_META[category]) return CATEGORY_META[category];
  if (typeof category === 'string') {
    const trimmed = category.trim();
    if (/^other:/i.test(trimmed)) {
      return { label: trimmed.slice(6).trim() || 'Other', emoji: '📍' };
    }
    if (trimmed.toLowerCase() === 'other') {
      return { label: 'Other', emoji: '📍' };
    }
    if (trimmed) return { label: trimmed, emoji: '📍' };
  }
  return { label: 'Other', emoji: '📍' };
}

function formatCardRating(listing) {
  const raw = listing && listing.rating ? String(listing.rating).trim() : '';
  const numericMatch = raw.match(/^\s*([1-5](?:\.\d+)?)\s*(?:\/\s*5)?\s*$/);
  if (numericMatch) {
    return `<span class="star">★</span> ${escapeHtml(numericMatch[1])}`;
  }
  if (raw) {
    return `<span class="star">★</span> ${escapeHtml(raw)}`;
  }
  if (listing && listing.verified) {
    return '<span class="star">✓</span> Verified';
  }
  return '<span class="star">★</span> New';
}

function renderFetchError(gridEl, metaEl, onRetry) {
  if (metaEl) metaEl.textContent = 'Could not load listings.';
  if (!gridEl) return;
  gridEl.innerHTML = '';
  const box = document.createElement('div');
  box.className = 'no-results';
  box.innerHTML = `
    <div class="no-results-emoji">⚠️</div>
    <h3>Unable to load listings</h3>
    <p>Please check your connection and try again.</p>
    <button type="button" class="btn-modal-next" style="margin-top:14px;">Retry</button>
  `;
  const retryBtn = box.querySelector('button');
  if (retryBtn && typeof onRetry === 'function') {
    retryBtn.addEventListener('click', () => {
      if (metaEl) metaEl.textContent = 'Loading listings…';
      onRetry();
    });
  }
  gridEl.appendChild(box);
}

/* ---- Shared: load listings from REST API (live database only, no demo fallback) ---- */
async function fetchListings() {
  const res = await fetch(safeAppUrl('/api/listings'));
  if (!res.ok) throw new Error('Failed to load listings: ' + res.status);
  const data = await res.json();
  if (data && Array.isArray(data.listings)) return data.listings;
  return [];
}

/* ---- Sort: promoted first, then rest ---- */
function sortListings(listings) {
  return [...listings].sort((a, b) => {
    if (a.promoted && !b.promoted) return -1;
    if (!a.promoted && b.promoted) return 1;
    return 0;
  });
}

/* ---- Format Price in Airbnb style ---- */
function formatPriceAirbnb(priceRange, category) {
  if (!priceRange) return '<strong>Price on request</strong>';
  const rawPrice = String(priceRange);

  if (rawPrice.includes('/')) {
    const parts = rawPrice.split('/');
    const main = parts[0].trim();
    const period = parts.slice(1).join('/').trim();
    return `<strong>${escapeHtml(main)}</strong> <span>/ ${escapeHtml(period)}</span>`;
  }
  if (rawPrice.includes(' avg')) {
    const base = rawPrice.replace(' avg', '').trim();
    return `<strong>${escapeHtml(base)}</strong> <span>/ avg</span>`;
  }
  if (rawPrice.includes(' callout')) {
    const base = rawPrice.replace(' callout', '').trim();
    return `<strong>${escapeHtml(base)}</strong> <span>/ callout</span>`;
  }
  if (rawPrice.includes(' service')) {
    const base = rawPrice.replace(' service', '').trim();
    return `<strong>${escapeHtml(base)}</strong> <span>/ service</span>`;
  }
  if (rawPrice.includes(' session')) {
    const base = rawPrice.replace(' session', '').trim();
    return `<strong>${escapeHtml(base)}</strong> <span>/ session</span>`;
  }
  
  let unit = 'night';
  if (['private-chef', 'personal-security', 'service'].includes(category)) {
    unit = 'day';
  } else if (category === 'restaurant' || category === 'lounge') {
    unit = 'avg spend';
  } else if (category === 'airport-pickup') {
    unit = 'trip';
  }

  return `<strong>${escapeHtml(rawPrice)}</strong> <span>/ ${escapeHtml(unit)}</span>`;
}

/* ---- Format Views Count in Jiji style (e.g. 1.2k views or 840 views) ---- */
function formatViewsCount(n) {
  const num = parseInt(n, 10) || 0;
  if (num >= 1000) {
    return (num / 1000).toFixed(1).replace(/\.0$/, '') + 'k';
  }
  return num.toLocaleString();
}

/* ---- Build an Airbnb-style card element ---- */
function buildCard(listing) {
  const meta = formatCategoryMeta(listing.category);
  const card = document.createElement('article');
  card.className = 'card';
  card.setAttribute('data-id', listing.id || '');

  let rawPhotos = [];
  if (Array.isArray(listing.photos) && listing.photos.length > 0) {
    rawPhotos = listing.photos.filter(Boolean);
  } else if (Array.isArray(listing.images) && listing.images.length > 0) {
    rawPhotos = listing.images.filter(Boolean);
  } else if (listing.image) {
    rawPhotos = [listing.image];
  }
  const photos = rawPhotos.map(sanitizeUrl).filter(Boolean);

  const hasPhoto = photos.length > 0;
  const isMultiPhoto = photos.length > 1;
  const safeName = escapeHtml(listing.name || 'Business Listing');
  const safeArea = escapeHtml(listing.area || 'Lagos');
  const safeDesc = escapeHtml(listing.description || '');
  const safeEmoji = escapeHtml(meta.emoji || '📍');
  const safeLabel = escapeHtml(meta.label || 'Other');

  let imgContent = '';
  if (isMultiPhoto) {
    const slidesHtml = photos.map((src, i) => `
      <div class="card-carousel-slide">
        <img src="${escapeHtml(src)}" alt="${safeName} ${i + 1}" class="card-img-photo" loading="lazy" onerror="this.style.display='none';">
      </div>
    `).join('');
    const dotsHtml = photos.map((_, i) => `<span class="card-carousel-dot ${i === 0 ? 'active' : ''}"></span>`).join('');

    imgContent = `
      <div class="card-carousel-track">
        ${slidesHtml}
      </div>
      <button type="button" class="card-carousel-btn prev" aria-label="Previous photo">‹</button>
      <button type="button" class="card-carousel-btn next" aria-label="Next photo">›</button>
      <div class="card-carousel-dots">${dotsHtml}</div>
    `;
  } else if (hasPhoto) {
    imgContent = `<img src="${escapeHtml(photos[0])}" alt="${safeName}" class="card-img-photo" loading="lazy" onerror="this.style.display='none'; this.nextElementSibling.style.display='block';"><span class="card-img-placeholder" style="display:none;">${safeEmoji}</span>`;
  } else {
    imgContent = `<span class="card-img-placeholder">${safeEmoji}</span>`;
  }

  card.innerHTML = `
    <div class="card-img">
      ${imgContent}
      <span class="card-category-badge">${safeLabel}</span>
      ${listing.promoted ? '<span class="card-promoted-tag"><span>★</span> Featured</span>' : ''}
      ${listing.verified ? '<span class="card-verified-badge">Verified</span>' : ''}
    </div>
    <div class="card-body">
      <div class="card-top-row">
        <div class="card-name">${safeName}</div>
        <div class="card-rating-clean">${formatCardRating(listing)}</div>
      </div>
      <div class="card-area">${safeArea}, Lagos</div>
      <div class="card-desc-snippet">${safeDesc}</div>
      <div class="card-price-row">${formatPriceAirbnb(listing.priceRange, listing.category)}</div>
    </div>
  `;

  if (isMultiPhoto) {
    const track = card.querySelector('.card-carousel-track');
    const btnPrev = card.querySelector('.card-carousel-btn.prev');
    const btnNext = card.querySelector('.card-carousel-btn.next');
    const dots = card.querySelectorAll('.card-carousel-dot');
    let cardIdx = 0;

    function updateCardDots(idx) {
      cardIdx = Math.max(0, Math.min(idx, photos.length - 1));
      dots.forEach((d, i) => d.classList.toggle('active', i === cardIdx));
    }

    if (btnPrev && track) {
      btnPrev.addEventListener('click', (e) => {
        e.stopPropagation();
        e.preventDefault();
        const prevIdx = cardIdx === 0 ? photos.length - 1 : cardIdx - 1;
        track.scrollTo({ left: prevIdx * track.clientWidth, behavior: 'smooth' });
        updateCardDots(prevIdx);
      });
    }

    if (btnNext && track) {
      btnNext.addEventListener('click', (e) => {
        e.stopPropagation();
        e.preventDefault();
        const nextIdx = cardIdx === photos.length - 1 ? 0 : cardIdx + 1;
        track.scrollTo({ left: nextIdx * track.clientWidth, behavior: 'smooth' });
        updateCardDots(nextIdx);
      });
    }

    if (track) {
      let scrollTimer;
      track.addEventListener('scroll', (e) => {
        e.stopPropagation();
        clearTimeout(scrollTimer);
        scrollTimer = setTimeout(() => {
          const w = track.clientWidth || 1;
          const detected = Math.round(track.scrollLeft / w);
          if (detected !== cardIdx) updateCardDots(detected);
        }, 40);
      }, { passive: true });
    }
  }

  card.addEventListener('click', () => {
    if (typeof window.trackEvent === 'function') {
      window.trackEvent('listing_card_clicked', {
        listing_id: listing.id,
        name: listing.name,
        category: listing.category,
        area: listing.area,
        promoted: Boolean(listing.promoted),
        verified: Boolean(listing.verified)
      });
    }
    window.location.href = safeAppUrl('/listing.html?id=' + encodeURIComponent(listing.id));
  });

  return card;
}

/* ---- Custom Category and Neighborhood UI handlers ---- */
window.handleCategoryChange = function(select) {
  const customWrap = document.getElementById('wrap-custom-category');
  if (customWrap) {
    customWrap.style.display = (select.value === 'other') ? 'block' : 'none';
    if (select.value === 'other') {
      const input = document.getElementById('form-custom-category');
      if (input) input.focus();
    }
  }
};

window.handleAreaChange = function(select) {
  const customWrap = document.getElementById('wrap-custom-area');
  if (customWrap) {
    customWrap.style.display = (select.value === 'Other') ? 'block' : 'none';
    if (select.value === 'Other') {
      const input = document.getElementById('form-custom-area');
      if (input) input.focus();
    }
  }
};

/* ========================================
   HOME PAGE (AIRBNB FEED EXPERIENCE)
   ======================================== */
async function initHome() {
  const grid         = document.getElementById('home-listings-grid');
  const resultsMeta  = document.getElementById('home-results-meta');
  const searchInput  = document.getElementById('home-search-input');
  const areaSelect   = document.getElementById('home-area-select');
  const chipVerified = document.getElementById('chip-verified');
  const chipFeatured = document.getElementById('chip-featured');
  const priceSelect  = document.getElementById('filter-price-select');
  const btnReset     = document.getElementById('btn-reset-filters');
  const catItems     = document.querySelectorAll('.category-scroll-wrap .cat-item');
  const capsuleBtn   = document.querySelector('.capsule-search-btn');

  let listings;
  try {
    listings = await fetchListings();
  } catch (e) {
    console.error('Lagos Directory: could not load listings.', e);
    renderFetchError(grid, resultsMeta, initHome);
    return;
  }

  let activeCategory = 'all';
  let searchQuery    = '';
  let activeArea     = 'all';
  let activePrice    = 'all';
  let verifiedOnly   = false;
  let featuredOnly   = false;

  function parseNumericPrice(priceStr) {
    if (!priceStr) return 0;
    const match = String(priceStr).match(/(\d[\d,]*)/);
    if (!match) return 0;
    const clean = match[1].replace(/,/g, '');
    return parseInt(clean, 10) || 0;
  }

  function matchesPriceTier(priceStr, tier) {
    if (tier === 'all') return true;
    const num = parseNumericPrice(priceStr);
    if (!num) return true; // Keep flexible for price on request
    if (tier === 'under-50k') return num < 50000;
    if (tier === '50k-150k') return num >= 50000 && num <= 150000;
    if (tier === '150k-300k') return num > 150000 && num <= 300000;
    if (tier === '300k-plus') return num > 300000;
    return true;
  }

  function updateResetButtonVisibility() {
    if (!btnReset) return;
    const isFiltered = activeCategory !== 'all' || activeArea !== 'all' || activePrice !== 'all' || verifiedOnly || featuredOnly || Boolean(searchQuery);
    btnReset.style.display = isFiltered ? 'inline-flex' : 'none';
  }

  function render() {
    updateResetButtonVisibility();
    let filtered = sortListings(listings);

    if (activeCategory !== 'all') {
      filtered = filtered.filter(l => l.category === activeCategory);
    }
    if (activeArea !== 'all') {
      filtered = filtered.filter(l => (l.area || '').toLowerCase().includes(activeArea.toLowerCase()));
    }
    if (verifiedOnly) {
      filtered = filtered.filter(l => l.verified);
    }
    if (featuredOnly) {
      filtered = filtered.filter(l => l.promoted);
    }
    if (activePrice !== 'all') {
      filtered = filtered.filter(l => matchesPriceTier(l.priceRange, activePrice));
    }
    if (searchQuery) {
      const q = searchQuery.toLowerCase();
      filtered = filtered.filter(l =>
        (l.name || '').toLowerCase().includes(q) ||
        (l.area || '').toLowerCase().includes(q) ||
        (l.description || '').toLowerCase().includes(q)
      );
    }

    if (!grid) return;
    grid.innerHTML = '';

    if (filtered.length === 0) {
      grid.innerHTML = `
        <div class="no-results">
          <div class="no-results-emoji">🔍</div>
          <h3>No places found in Lagos</h3>
          <p>Try resetting your filters or search for another neighborhood.</p>
        </div>`;
      if (resultsMeta) resultsMeta.innerHTML = 'Showing <strong>0</strong> places';
      return;
    }

    const promoted = filtered.filter(l => l.promoted);
    const regular  = filtered.filter(l => !l.promoted);

    /* --- Featured section --- */
    if (promoted.length > 0) {
      const label = document.createElement('div');
      label.className = 'grid-section-label';
      label.innerHTML = '<span class="star-tag">★</span> Featured in Lagos';
      grid.appendChild(label);
      promoted.forEach(l => grid.appendChild(buildCard(l)));
    }

    /* --- All listings section --- */
    if (regular.length > 0) {
      const label = document.createElement('div');
      label.className = 'grid-section-label regular';
      label.textContent = promoted.length > 0 ? 'All Lagos Listings' : 'Listings';
      grid.appendChild(label);
      regular.forEach(l => grid.appendChild(buildCard(l)));
    }

    if (resultsMeta) {
      resultsMeta.innerHTML = `Showing <strong>${filtered.length}</strong> verified spot${filtered.length !== 1 ? 's' : ''} in Lagos${promoted.length ? ` &nbsp;·&nbsp; <span>${promoted.length} featured</span>` : ''}`;
    }
  }

  /* Category click & keyboard accessibility */
  catItems.forEach(item => {
    item.addEventListener('click', () => {
      catItems.forEach(i => {
        i.classList.remove('active');
        i.setAttribute('aria-selected', 'false');
      });
      item.classList.add('active');
      item.setAttribute('aria-selected', 'true');
      activeCategory = item.dataset.category || 'all';
      if (typeof window.trackEvent === 'function') {
        window.trackEvent('filter_category_selected', { category: activeCategory });
      }
      render();
    });
    item.addEventListener('keydown', e => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        item.click();
      }
    });
  });

  /* Search Input & Capsule Search Button */
  let searchDebounceTimer = null;
  if (searchInput) {
    searchInput.addEventListener('input', e => {
      searchQuery = e.target.value.trim();
      render();
      clearTimeout(searchDebounceTimer);
      if (searchQuery.length >= 2) {
        searchDebounceTimer = setTimeout(() => {
          if (typeof window.trackEvent === 'function') {
            window.trackEvent('search_performed', { query: searchQuery, area: activeArea });
          }
        }, 600);
      }
    });

    searchInput.addEventListener('keydown', e => {
      if (e.key === 'Enter') {
        e.preventDefault();
        searchQuery = searchInput.value.trim();
        render();
        if (grid) {
          grid.scrollIntoView({ behavior: 'smooth', block: 'start' });
        }
      }
    });
  }

  if (capsuleBtn) {
    capsuleBtn.addEventListener('click', e => {
      e.preventDefault();
      if (searchInput) searchQuery = searchInput.value.trim();
      if (areaSelect) activeArea = areaSelect.value || 'all';
      render();
      if (grid) {
        grid.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
      if (typeof window.trackEvent === 'function') {
        window.trackEvent('search_capsule_submitted', { query: searchQuery, area: activeArea });
      }
    });
  }

  /* Area Dropdown */
  if (areaSelect) {
    const existingValues = new Set(Array.from(areaSelect.options).map(o => o.value.toLowerCase()));
    listings.forEach(l => {
      if (l.area && !existingValues.has(l.area.toLowerCase())) {
        existingValues.add(l.area.toLowerCase());
        const opt = document.createElement('option');
        opt.value = l.area;
        opt.textContent = l.area;
        areaSelect.appendChild(opt);
      }
    });

    areaSelect.addEventListener('change', e => {
      activeArea = e.target.value;
      if (typeof window.trackEvent === 'function') {
        window.trackEvent('filter_area_selected', { area: activeArea });
      }
      render();
    });
  }

  /* Price Tier Filter */
  if (priceSelect) {
    priceSelect.addEventListener('change', e => {
      activePrice = e.target.value;
      if (typeof window.trackEvent === 'function') {
        window.trackEvent('filter_price_selected', { price_tier: activePrice });
      }
      render();
    });
  }

  /* Verified Filter Chip */
  if (chipVerified) {
    chipVerified.addEventListener('click', () => {
      verifiedOnly = !verifiedOnly;
      chipVerified.classList.toggle('active', verifiedOnly);
      chipVerified.setAttribute('aria-checked', String(verifiedOnly));
      render();
    });
  }

  /* Featured Filter Chip */
  if (chipFeatured) {
    chipFeatured.addEventListener('click', () => {
      featuredOnly = !featuredOnly;
      chipFeatured.classList.toggle('active', featuredOnly);
      chipFeatured.setAttribute('aria-checked', String(featuredOnly));
      render();
    });
  }

  /* Reset Filters Button */
  if (btnReset) {
    btnReset.addEventListener('click', () => {
      activeCategory = 'all';
      searchQuery = '';
      activeArea = 'all';
      activePrice = 'all';
      verifiedOnly = false;
      featuredOnly = false;

      if (searchInput) searchInput.value = '';
      if (areaSelect) areaSelect.value = 'all';
      if (priceSelect) priceSelect.value = 'all';
      if (chipVerified) {
        chipVerified.classList.remove('active');
        chipVerified.setAttribute('aria-checked', 'false');
      }
      if (chipFeatured) {
        chipFeatured.classList.remove('active');
        chipFeatured.setAttribute('aria-checked', 'false');
      }
      catItems.forEach(i => {
        i.classList.remove('active');
        i.setAttribute('aria-selected', 'false');
      });
      const allCat = document.querySelector('.cat-item[data-category="all"]');
      if (allCat) {
        allCat.classList.add('active');
        allCat.setAttribute('aria-selected', 'true');
      }

      render();
    });
  }

  /* Pre-select category if specified in URL */
  const params = new URLSearchParams(window.location.search);
  const catParam = params.get('category');
  if (catParam) {
    const target = Array.from(catItems).find(el => el.dataset.category === catParam);
    if (target) {
      target.click();
      return;
    }
  }

  render();
}

/* ========================================
   AIRBNB-STYLE QUESTIONNAIRE MODAL CONTROLLER
   ======================================== */
function initBusinessModal() {
  const backdrop     = document.getElementById('business-modal-backdrop');
  const btnOpen      = document.getElementById('btn-open-list-modal');
  const btnClose     = document.getElementById('btn-close-modal');
  const form         = document.getElementById('business-listing-form');
  const errAlert     = document.getElementById('modal-error-alert');
  const errMsg       = document.getElementById('modal-error-msg');

  if (!backdrop) return;

  const step1        = document.getElementById('modal-step-1');
  const step2        = document.getElementById('modal-step-2');
  const step3        = document.getElementById('modal-step-3');
  const stepAuth     = document.getElementById('modal-step-auth');
  const stepVendorProfile = document.getElementById('modal-step-vendor-profile');
  const stepSuccess  = document.getElementById('modal-step-success');
  const stepBar      = document.getElementById('modal-step-bar');

  const chipVendor   = document.getElementById('modal-vendor-session-chip');
  const badgeEmail   = document.getElementById('modal-vendor-email-badge');
  const linkSwitch   = document.getElementById('link-modal-switch-account');

  const seg1         = document.getElementById('step-seg-1');
  const seg2         = document.getElementById('step-seg-2');
  const seg3         = document.getElementById('step-seg-3');

  const btnPrev      = document.getElementById('btn-modal-prev');
  const btnNext      = document.getElementById('btn-modal-next');
  const btnSubmit    = document.getElementById('btn-modal-submit');
  const btnDone      = document.getElementById('btn-success-done');
  const footerCtrl   = document.getElementById('modal-footer-controls');

  const allPlanCards = document.querySelectorAll('.plan-selection-grid .plan-card');

  let currentStep = 1;
  let selectedPlan = 'verified';
  let uploadedPhotos = []; // stores base64 strings
  let successRedirectTimer = null;

  function selectPlanCard(card) {
    if (!card) return;
    allPlanCards.forEach(c => {
      c.classList.remove('active');
      c.setAttribute('aria-checked', 'false');
    });
    card.classList.add('active');
    card.setAttribute('aria-checked', 'true');
    selectedPlan = card.dataset.plan || 'verified';
  }

  async function hydratePlanCards() {
    if (typeof window.ensurePaymentConfig !== 'function') return;
    try {
      const cfg = await window.ensurePaymentConfig();
      if (!cfg || !cfg.plans) return;
      ['verified', 'featured_1w', 'featured_2w', 'featured'].forEach(key => {
        const plan = cfg.plans[key];
        const card = Array.from(allPlanCards).find(c => c.dataset.plan === key);
        if (!plan || !card) return;
        const priceEl = card.querySelector('.plan-card-price');
        const periodEl = card.querySelector('.plan-card-period');
        if (priceEl && plan.amount !== undefined && plan.amount !== null) {
          priceEl.textContent = '₦' + Number(plan.amount).toLocaleString();
        }
        if (periodEl) {
          periodEl.textContent = plan.featured_days
            ? `/ ${plan.featured_days} days featured`
            : `/ ${plan.active_days || 30} days`;
        }
      });
    } catch (_) {}
  }

  function getVendorAuth() {
    let token = '';
    let user = null;
    if (window.LagosAuth) {
      token = window.LagosAuth.getToken();
      user = window.LagosAuth.getUser();
    }
    if (!token) {
      token = localStorage.getItem('lagos_session_token') || localStorage.getItem('lagos_vendor_token') || '';
    }
    if (!user) {
      try {
        user = JSON.parse(localStorage.getItem('lagos_auth_user') || localStorage.getItem('lagos_vendor_user') || '{}');
      } catch (_) {}
    }
    return { token, user };
  }

  function applyVendorToForm(user) {
    if (!user) return;
    const vp = user.vendor_profile || user;
    if (chipVendor) {
      chipVendor.style.display = 'flex';
      if (badgeEmail) {
        badgeEmail.textContent = vp.business_name ? `${vp.business_name} (${user.email || vp.email || ''})` : (user.email || 'Vendor');
      }
    }
    const nameEl = document.getElementById('form-name');
    if (nameEl && !nameEl.value && vp.business_name) nameEl.value = vp.business_name;

    const rcEl = document.getElementById('form-rc-number');
    if (rcEl && !rcEl.value && (vp.cac_number || vp.rc_number)) rcEl.value = vp.cac_number || vp.rc_number;

    const waEl = document.getElementById('form-whatsapp');
    if (waEl && !waEl.value && vp.whatsapp) waEl.value = vp.whatsapp;

    const contactNameEl = document.getElementById('form-contact-name');
    if (contactNameEl && !contactNameEl.value && (user.display_name || vp.business_name)) {
      contactNameEl.value = user.display_name || vp.business_name;
    }

    const emailEl = document.getElementById('form-contact-email');
    if (emailEl && !emailEl.value && (user.email || vp.email)) emailEl.value = user.email || vp.email;
  }

  const dropZone     = document.getElementById('photo-drop-zone');
  const photosInput  = document.getElementById('form-photos-input');
  const previewGrid  = document.getElementById('photo-preview-grid');

  // Photo Upload & Preview Logic
  if (dropZone && photosInput && previewGrid) {
    dropZone.addEventListener('click', () => photosInput.click());

    dropZone.addEventListener('dragover', e => {
      e.preventDefault();
      dropZone.classList.add('dragover');
    });

    dropZone.addEventListener('dragleave', () => {
      dropZone.classList.remove('dragover');
    });

    dropZone.addEventListener('drop', e => {
      e.preventDefault();
      dropZone.classList.remove('dragover');
      if (e.dataTransfer && e.dataTransfer.files) {
        handleFiles(e.dataTransfer.files);
      }
    });

    photosInput.addEventListener('change', e => {
      if (e.target.files) {
        handleFiles(e.target.files);
      }
    });

    function handleFiles(files) {
      hideError();
      const validTypes = ['image/jpeg', 'image/png', 'image/webp'];
      
      Array.from(files).forEach(file => {
        if (uploadedPhotos.length >= 3) {
          showError('You can upload a maximum of 3 photos.');
          return;
        }
        if (!validTypes.includes(file.type)) {
          showError('Only JPEG, PNG, or WebP images are allowed.');
          return;
        }
        if (file.size > 5 * 1024 * 1024) {
          showError('Each photo must be smaller than 5MB.');
          return;
        }

        const reader = new FileReader();
        reader.onload = ev => {
          const safeDataUrl = sanitizeDataImageUrl(ev.target && ev.target.result);
          if (safeDataUrl && uploadedPhotos.length < 3) {
            uploadedPhotos.push(safeDataUrl);
            renderPreviews();
          }
        };
        reader.readAsDataURL(file);
      });
    }

    function renderPreviews() {
      previewGrid.innerHTML = '';
      uploadedPhotos.forEach((src, idx) => {
        const safeSrc = sanitizeDataImageUrl(src);
        if (!safeSrc) return;
        const thumb = document.createElement('div');
        thumb.className = 'photo-thumb-card';
        thumb.innerHTML = `
          <img src="${escapeHtml(safeSrc)}" alt="Uploaded preview ${idx + 1}">
          <button type="button" class="photo-thumb-delete" title="Remove photo" aria-label="Remove photo ${idx + 1}" data-idx="${idx}">✕</button>
        `;
        thumb.querySelector('.photo-thumb-delete').addEventListener('click', (ev) => {
          ev.stopPropagation();
          uploadedPhotos.splice(idx, 1);
          renderPreviews();
        });
        previewGrid.appendChild(thumb);
      });
    }
  }

  function showError(msg) {
    errMsg.textContent = msg;
    errAlert.style.display = 'flex';
  }

  function hideError() {
    errAlert.style.display = 'none';
  }

  function openModal() {
    if (successRedirectTimer) {
      clearInterval(successRedirectTimer);
      successRedirectTimer = null;
    }
    if (stepSuccess) stepSuccess.style.display = 'none';
    if (btnSubmit) {
      btnSubmit.disabled = false;
      btnSubmit.textContent = 'Submit Application for Review (Free) ✓';
    }
    backdrop.classList.add('open');
    document.body.style.overflow = 'hidden';
    hideError();
    hydratePlanCards();
    const { token, user } = getVendorAuth();
    if (!token) {
      currentStep = 0;
    } else if (user && !user.has_vendor_profile && !user.business_name) {
      currentStep = 0.5;
    } else {
      currentStep = 1;
      applyVendorToForm(user);
      loadDraft();
    }
    updateStepUI();
    if (typeof window.trackEvent === 'function') {
      window.trackEvent('onboarding_modal_opened', { step: currentStep });
    }
  }

  function closeModal() {
    if (successRedirectTimer) {
      clearInterval(successRedirectTimer);
      successRedirectTimer = null;
    }
    if (backdrop.classList.contains('open') && typeof window.trackEvent === 'function') {
      window.trackEvent('onboarding_modal_closed', { step_abandoned: currentStep });
    }
    backdrop.classList.remove('open');
    document.body.style.overflow = '';
  }

  // Open triggers
  if (btnOpen) btnOpen.addEventListener('click', openModal);
  if (btnClose) btnClose.addEventListener('click', closeModal);
  if (btnDone) btnDone.addEventListener('click', closeModal);

  // Wire Google Sign-In & Progressive Profiling
  const btnGoogle = document.getElementById('btn-google-signin');
  if (btnGoogle && window.LagosAuth) {
    btnGoogle.addEventListener('click', async () => {
      try {
        hideError();
        btnGoogle.disabled = true;
        btnGoogle.textContent = 'Connecting…';
        await window.LagosAuth.signInWithGoogle();
      } catch (err) {
        showError(err.message || 'Google Sign-In failed.');
        btnGoogle.disabled = false;
        btnGoogle.innerHTML = `<svg width="18" height="18" viewBox="0 0 18 18"><path fill="#4285F4" d="M17.64 9.2c0-.637-.057-1.251-.164-1.84H9v3.481h4.844c-.209 1.125-.843 2.078-1.796 2.717v2.258h2.908c1.702-1.567 2.684-3.874 2.684-6.616z"/><path fill="#34A853" d="M9 18c2.43 0 4.467-.806 5.956-2.184l-2.908-2.258c-.806.54-1.837.86-3.048.86-2.344 0-4.328-1.584-5.036-3.711H.957v2.332A8.997 8.997 0 0 0 9 18z"/><path fill="#FBBC05" d="M3.964 10.707c-.18-.54-.282-1.117-.282-1.707s.102-1.167.282-1.707V4.961H.957A8.996 8.996 0 0 0 0 9c0 1.452.348 2.827.957 4.039l3.007-2.332z"/><path fill="#EA4335" d="M9 3.58c1.321 0 2.508.454 3.44 1.345l2.582-2.58C13.463.891 11.426 0 9 0A8.997 8.997 0 0 0 .957 4.961L3.964 7.293C4.672 5.166 6.656 3.58 9 3.58z"/></svg> Continue with Google`;
      }
    });
  }

  const btnSaveProfile = document.getElementById('btn-save-vendor-profile');
  if (btnSaveProfile && window.LagosAuth) {
    btnSaveProfile.addEventListener('click', async () => {
      hideError();
      const bName = (document.getElementById('profile-business-name')?.value || '').trim();
      const rcNum = (document.getElementById('profile-cac-number')?.value || '').trim().toUpperCase();
      const phone = (document.getElementById('profile-whatsapp')?.value || '').trim();

      if (!bName) return showError('Business name is required.');
      if (!rcNum || rcNum.length < 3) return showError('CAC Registration Number (RC/BN) is required.');
      if (!phone) return showError('WhatsApp contact number is required.');

      btnSaveProfile.disabled = true;
      btnSaveProfile.textContent = 'Saving Profile…';

      try {
        const res = await window.LagosAuth.saveVendorProfile({
          business_name: bName,
          cac_number: rcNum,
          whatsapp: phone
        });
        applyVendorToForm(res.vendor_profile);
        loadDraft();
        syncVendorNavState();
        currentStep = 1;
        updateStepUI();
      } catch (err) {
        showError(err.message || 'Failed to save vendor profile.');
      } finally {
        btnSaveProfile.disabled = false;
        btnSaveProfile.textContent = 'Save Profile & Continue to Listing →';
      }
    });
  }

  // Wire Auth Gate inside Listing Modal
  const btnAuthReg = document.getElementById('btn-auth-register');
  const btnAuthLog = document.getElementById('btn-auth-login');
  const linkShowLog = document.getElementById('link-show-login');
  const linkShowReg = document.getElementById('link-show-register');
  const authGateReg = document.getElementById('auth-gate-register');
  const authGateLog = document.getElementById('auth-gate-login');

  if (linkShowLog && authGateReg && authGateLog) {
    linkShowLog.addEventListener('click', e => {
      e.preventDefault();
      authGateReg.style.display = 'none';
      authGateLog.style.display = 'block';
      hideError();
    });
  }
  if (linkShowReg && authGateReg && authGateLog) {
    linkShowReg.addEventListener('click', e => {
      e.preventDefault();
      authGateLog.style.display = 'none';
      authGateReg.style.display = 'block';
      hideError();
    });
  }
  if (linkSwitch) {
    linkSwitch.addEventListener('click', e => {
      e.preventDefault();
      if (window.LagosAuth && typeof window.LagosAuth.signOut === 'function') {
        window.LagosAuth.signOut();
      } else {
        localStorage.removeItem('lagos_vendor_token');
        localStorage.removeItem('lagos_vendor_user');
        localStorage.removeItem('lagos_session_token');
        localStorage.removeItem('lagos_auth_user');
      }
      if (chipVendor) chipVendor.style.display = 'none';
      currentStep = 0;
      updateStepUI();
    });
  }

  if (btnAuthReg) {
    btnAuthReg.addEventListener('click', async () => {
      hideError();
      const bName = (document.getElementById('auth-business-name')?.value || '').trim();
      const rcNum = (document.getElementById('auth-rc-number')?.value || '').trim().toUpperCase();
      const email = (document.getElementById('auth-email')?.value || '').trim().toLowerCase();
      const phone = (document.getElementById('auth-whatsapp')?.value || '').trim();
      const pass  = (document.getElementById('auth-password')?.value || '').trim();

      if (!bName) return showError('Please enter your business name.');
      if (!rcNum || rcNum.length < 3) return showError('CAC Registration Number (RC/BN) is required.');
      if (!email || !email.includes('@')) return showError('Please enter a valid business email.');
      if (!phone) return showError('Please enter your WhatsApp number.');
      if (!pass || pass.length < 6) return showError('Password must be at least 6 characters.');

      btnAuthReg.disabled = true;
      btnAuthReg.textContent = 'Creating Account…';

      try {
        const res = await fetch(safeAppUrl('/api/vendor/register'), {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ business_name: bName, rc_number: rcNum, email, whatsapp: phone, password: pass })
        });
        const data = await res.json().catch(() => ({}));
        btnAuthReg.disabled = false;
        btnAuthReg.textContent = 'Create Account & Continue →';
        if (!res.ok) {
          return showError(data.error || 'Registration failed.');
        }

        const vendorObj = data.vendor || {};
        const normalizedUser = {
          ...vendorObj,
          display_name: vendorObj.business_name || bName,
          has_vendor_profile: true,
          vendor_profile: vendorObj
        };
        localStorage.setItem('lagos_vendor_token', data.token);
        localStorage.setItem('lagos_session_token', data.token);
        localStorage.setItem('lagos_vendor_user', JSON.stringify(normalizedUser));
        localStorage.setItem('lagos_auth_user', JSON.stringify(normalizedUser));
        applyVendorToForm(normalizedUser);
        loadDraft();
        syncVendorNavState();
        currentStep = 1;
        updateStepUI();
      } catch (err) {
        btnAuthReg.disabled = false;
        btnAuthReg.textContent = 'Create Account & Continue →';
        showError('Network error. Please try again.');
      }
    });
  }

  if (btnAuthLog) {
    btnAuthLog.addEventListener('click', async () => {
      hideError();
      const email = (document.getElementById('auth-login-email')?.value || '').trim().toLowerCase();
      const pass  = (document.getElementById('auth-login-password')?.value || '').trim();

      if (!email || !email.includes('@')) return showError('Please enter your vendor email.');
      if (!pass) return showError('Please enter your password.');

      btnAuthLog.disabled = true;
      btnAuthLog.textContent = 'Signing in…';

      try {
        const res = await fetch(safeAppUrl('/api/vendor/login'), {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ email, password: pass })
        });
        const data = await res.json().catch(() => ({}));
        btnAuthLog.disabled = false;
        btnAuthLog.textContent = 'Sign In & Continue →';
        if (!res.ok) {
          return showError(data.error || 'Incorrect email or password.');
        }

        const vendorObj = data.vendor || {};
        const normalizedUser = {
          ...vendorObj,
          display_name: vendorObj.business_name || '',
          has_vendor_profile: true,
          vendor_profile: vendorObj
        };
        localStorage.setItem('lagos_vendor_token', data.token);
        localStorage.setItem('lagos_session_token', data.token);
        localStorage.setItem('lagos_vendor_user', JSON.stringify(normalizedUser));
        localStorage.setItem('lagos_auth_user', JSON.stringify(normalizedUser));
        applyVendorToForm(normalizedUser);
        loadDraft();
        syncVendorNavState();
        currentStep = 1;
        updateStepUI();
      } catch (err) {
        btnAuthLog.disabled = false;
        btnAuthLog.textContent = 'Sign In & Continue →';
        showError('Network error. Please try again.');
      }
    });
  }

  // Prevent accidental backdrop dismissals while filling the application:
  // The modal stays open until the user explicitly clicks the ✕ close button or completes registration.

  // Route Enter key accurately based on current modal step (do not bypass Step 0 or 0.5)
  form.addEventListener('keydown', e => {
    if (e.key !== 'Enter') return;
    if (e.target.tagName === 'TEXTAREA' || e.target.tagName === 'BUTTON' || e.target.tagName === 'A') return;
    if (e.target && typeof e.target.closest === 'function' && e.target.closest('.plan-card, [role="radio"], [role="tab"]')) return;
    e.preventDefault();
    if (currentStep === 0) {
      const isLoginVisible = authGateLog && authGateLog.style.display !== 'none';
      if (isLoginVisible && btnAuthLog) btnAuthLog.click();
      else if (btnAuthReg) btnAuthReg.click();
    } else if (currentStep === 0.5) {
      if (btnSaveProfile) btnSaveProfile.click();
    } else if (currentStep >= 1 && currentStep < 3) {
      if (btnNext) btnNext.click();
    } else if (currentStep === 3) {
      if (btnSubmit) btnSubmit.click();
    }
  });

  // Close on ESC key
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && backdrop.classList.contains('open')) {
      closeModal();
    }
  });

  // Dynamic Plan selection (supports verified, featured_1w, featured_2w, and featured)
  allPlanCards.forEach(card => {
    card.addEventListener('click', () => {
      selectPlanCard(card);
      if (typeof window.trackEvent === 'function') {
        window.trackEvent('onboarding_plan_selected', { plan_tier: selectedPlan });
      }
      saveDraft();
    });
    card.addEventListener('keydown', e => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        e.stopPropagation();
        card.click();
      }
    });
  });

  function updateStepUI() {
    hideError();
    const isGate = currentStep === 0 || currentStep === 0.5;
    if (stepAuth) stepAuth.style.display = currentStep === 0 ? 'block' : 'none';
    if (stepVendorProfile) stepVendorProfile.style.display = currentStep === 0.5 ? 'block' : 'none';
    if (stepBar) stepBar.style.display = isGate ? 'none' : 'flex';
    if (footerCtrl) footerCtrl.style.display = isGate ? 'none' : 'flex';

    step1.style.display = currentStep === 1 ? 'block' : 'none';
    step2.style.display = currentStep === 2 ? 'block' : 'none';
    step3.style.display = currentStep === 3 ? 'block' : 'none';

    seg1.className = 'step-segment ' + (currentStep >= 1 ? 'active' : '');
    seg2.className = 'step-segment ' + (currentStep >= 2 ? 'active' : '');
    seg3.className = 'step-segment ' + (currentStep >= 3 ? 'active' : '');

    btnPrev.style.visibility = currentStep > 1 ? 'visible' : 'hidden';

    if (typeof window.trackEvent === 'function') {
      window.trackEvent('onboarding_step_viewed', { step: currentStep });
    }

    if (currentStep === 1) {
      btnNext.style.display = 'inline-flex';
      btnNext.textContent = 'Next: Rates & Socials →';
      btnSubmit.style.display = 'none';
    } else if (currentStep === 2) {
      btnNext.style.display = 'inline-flex';
      btnNext.textContent = 'Next: Owner & Plan →';
      btnSubmit.style.display = 'none';
    } else if (currentStep === 3) {
      btnNext.style.display = 'none';
      btnSubmit.style.display = 'inline-flex';
      btnSubmit.textContent = 'Submit Application for Review (Free) ✓';
    }
  }

  function validateStep(step) {
    hideError();
    if (step < 1 || step > 3) return false;
    if (step === 1) {
      const name = document.getElementById('form-name').value.trim();
      const rc   = (document.getElementById('form-rc-number')?.value || '').trim();
      let cat  = document.getElementById('form-category').value;
      if (cat === 'other') {
        const customCat = (document.getElementById('form-custom-category')?.value || '').trim();
        if (!customCat) { showError('Please type your custom category.'); return false; }
        cat = customCat;
      }

      let area = document.getElementById('form-area').value;
      if (area === 'Other') {
        const customArea = (document.getElementById('form-custom-area')?.value || '').trim();
        if (!customArea) { showError('Please type your neighborhood / area.'); return false; }
        area = customArea;
      }

      const desc = document.getElementById('form-desc').value.trim();

      if (!name) { showError('Please enter your business or brand name.'); return false; }
      if (!rc || rc.length < 3) { showError('CAC Registration Number (RC/BN) is required. Lagos Updates only lists registered businesses.'); return false; }
      if (!cat)  { showError('Please choose or enter a category.'); return false; }
      if (!area) { showError('Please select or enter a neighborhood in Lagos.'); return false; }
      if (!desc || desc.length < 10) { showError('Please provide a short description (at least 10 characters).'); return false; }
      return true;
    }

    if (step === 2) {
      const wa = document.getElementById('form-whatsapp').value.trim();
      if (!wa) { showError('Please provide a valid WhatsApp or phone number.'); return false; }
      return true;
    }

    if (step === 3) {
      const contactName  = document.getElementById('form-contact-name').value.trim();
      const contactEmail = document.getElementById('form-contact-email').value.trim();
      if (!contactName) { showError('Please provide your name.'); return false; }
      if (!contactEmail || !contactEmail.includes('@')) { showError('Please provide a valid contact email.'); return false; }
      return true;
    }

    return false;
  }

  btnNext.addEventListener('click', () => {
    if (currentStep < 1 || currentStep >= 3) return;
    if (validateStep(currentStep)) {
      saveDraft();
      currentStep++;
      updateStepUI();
    }
  });

  btnPrev.addEventListener('click', () => {
    if (currentStep > 1) {
      currentStep--;
      updateStepUI();
    }
  });

  // Local storage auto-save draft
  function saveDraft() {
    try {
      const draft = {
        name: document.getElementById('form-name')?.value || '',
        rcNumber: document.getElementById('form-rc-number')?.value || '',
        category: document.getElementById('form-category')?.value || '',
        customCategory: document.getElementById('form-custom-category')?.value || '',
        area: document.getElementById('form-area')?.value || '',
        customArea: document.getElementById('form-custom-area')?.value || '',
        description: document.getElementById('form-desc')?.value || '',
        price: document.getElementById('form-price')?.value || '',
        whatsapp: document.getElementById('form-whatsapp')?.value || '',
        instagram: document.getElementById('form-instagram')?.value || '',
        contactName: document.getElementById('form-contact-name')?.value || '',
        contactEmail: document.getElementById('form-contact-email')?.value || '',
        plan: selectedPlan
      };
      localStorage.setItem('lagos_listing_draft', JSON.stringify(draft));
    } catch (_) {}
  }

  function loadDraft() {
    try {
      // 1. If vendor is logged in, prefill from vendor profile
      const rawVendor = localStorage.getItem('lagos_auth_user') || localStorage.getItem('lagos_vendor_user');
      if (rawVendor) {
        try {
          const parsed = JSON.parse(rawVendor);
          const vp = parsed.vendor_profile || parsed;
          const emailEl = document.getElementById('form-contact-email');
          const nameEl  = document.getElementById('form-contact-name');
          const waEl    = document.getElementById('form-whatsapp');
          const rcEl    = document.getElementById('form-rc-number');
          if (emailEl && !emailEl.value && (parsed.email || vp.email)) emailEl.value = parsed.email || vp.email;
          if (nameEl && !nameEl.value && (parsed.display_name || vp.business_name)) nameEl.value = parsed.display_name || vp.business_name;
          if (waEl && !waEl.value && vp.whatsapp) waEl.value = vp.whatsapp;
          if (rcEl && !rcEl.value && (vp.cac_number || vp.rc_number)) rcEl.value = vp.cac_number || vp.rc_number;
        } catch (_) {}
      }

      const raw = localStorage.getItem('lagos_listing_draft');
      if (!raw) return;
      const draft = JSON.parse(raw);
      if (draft.name) document.getElementById('form-name').value = draft.name;
      if (draft.rcNumber) document.getElementById('form-rc-number').value = draft.rcNumber;
      const catEl = document.getElementById('form-category');
      if (draft.category && catEl) {
        catEl.value = draft.category;
        window.handleCategoryChange(catEl);
      }
      if (draft.customCategory) {
        const customCatEl = document.getElementById('form-custom-category');
        if (customCatEl) customCatEl.value = draft.customCategory;
      }
      const areaEl = document.getElementById('form-area');
      if (draft.area && areaEl) {
        areaEl.value = draft.area;
        window.handleAreaChange(areaEl);
      }
      if (draft.customArea) {
        const customAreaEl = document.getElementById('form-custom-area');
        if (customAreaEl) customAreaEl.value = draft.customArea;
      }
      if (draft.description) document.getElementById('form-desc').value = draft.description;
      if (draft.price) document.getElementById('form-price').value = draft.price;
      if (draft.whatsapp) document.getElementById('form-whatsapp').value = draft.whatsapp;
      if (draft.instagram) document.getElementById('form-instagram').value = draft.instagram;
      if (draft.contactName) document.getElementById('form-contact-name').value = draft.contactName;
      if (draft.contactEmail) document.getElementById('form-contact-email').value = draft.contactEmail;
      if (draft.plan) {
        const planKey = draft.plan === 'featured_1m' ? 'featured' : draft.plan;
        const planCard = Array.from(allPlanCards).find(c => c.dataset.plan === planKey) || document.getElementById('card-plan-verified');
        if (planCard) selectPlanCard(planCard);
      }
    } catch (_) {}
  }

  // Submit Handler
  form.addEventListener('submit', async e => {
    e.preventDefault();
    if (!validateStep(3)) return;

    const { token } = getVendorAuth();
    if (!token) {
      currentStep = 0;
      updateStepUI();
      showError('Please sign in or create a vendor account to submit your business.');
      return;
    }

    const rcInput = document.getElementById('form-rc-number');
    const rcNumber = rcInput ? rcInput.value.trim().toUpperCase() : '';
    if (!rcNumber || rcNumber.length < 3) {
      currentStep = 1;
      updateStepUI();
      showError('CAC Registration Number (RC/BN) is required. Lagos Updates only lists registered businesses.');
      return;
    }

    btnSubmit.disabled = true;
    btnSubmit.textContent = 'Submitting application…';
    hideError();

    let finalCat = document.getElementById('form-category').value;
    if (finalCat === 'other') {
      const customCat = (document.getElementById('form-custom-category')?.value || '').trim();
      finalCat = customCat ? `other: ${customCat}` : 'other';
    }

    let finalArea = document.getElementById('form-area').value;
    if (finalArea === 'Other') {
      const customArea = (document.getElementById('form-custom-area')?.value || '').trim();
      if (customArea) finalArea = customArea;
    }

    const payload = {
      business_name: document.getElementById('form-name').value.trim(),
      rc_number: rcNumber,
      category: finalCat,
      area: finalArea,
      description: document.getElementById('form-desc').value.trim(),
      price_range: document.getElementById('form-price').value.trim(),
      whatsapp: document.getElementById('form-whatsapp').value.trim(),
      instagram: document.getElementById('form-instagram').value.trim(),
      drive_link: '',
      photos: uploadedPhotos,
      contact_name: document.getElementById('form-contact-name').value.trim(),
      contact_email: document.getElementById('form-contact-email').value.trim(),
      plan_tier: selectedPlan,
      website_url_hp: document.getElementById('form-hp').value // Honeypot
    };

    try {
      const res = await fetch(safeAppUrl('/api/submissions'), {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Authorization': `Bearer ${token}`
        },
        body: JSON.stringify(payload)
      });

      const data = await res.json().catch(() => ({}));

      if (!res.ok) {
        if (res.status === 401) {
          if (window.LagosAuth && typeof window.LagosAuth.signOut === 'function') {
            window.LagosAuth.signOut(true);
          } else {
            localStorage.removeItem('lagos_session_token');
            localStorage.removeItem('lagos_vendor_token');
            localStorage.removeItem('lagos_auth_user');
            localStorage.removeItem('lagos_vendor_user');
          }
          currentStep = 0;
          updateStepUI();
          showError('Your sign-in session expired. Please sign in again to submit your business.');
          btnSubmit.disabled = false;
          btnSubmit.textContent = 'Submit Application →';
          return;
        }
        showError(data.error || 'Submission failed. Please check your information and try again.');
        btnSubmit.disabled = false;
        btnSubmit.textContent = 'Submit Application for Review (Free) ✓';
        return;
      }

      // Success! Track telemetry
      if (typeof window.trackEvent === 'function') {
        window.trackEvent('onboarding_submitted', {
          submission_id: data.submission_id,
          business_name: payload.business_name,
          category: payload.category,
          area: payload.area,
          plan_tier: payload.plan_tier,
          has_photos: (payload.photos && payload.photos.length > 0)
        });
      }

      // Clear draft & form
      localStorage.removeItem('lagos_listing_draft');
      form.reset();
      uploadedPhotos = [];
      if (previewGrid) previewGrid.innerHTML = '';

      // Transition to success screen
      step1.style.display = 'none';
      step2.style.display = 'none';
      step3.style.display = 'none';
      if (stepBar) stepBar.style.display = 'none';
      footerCtrl.style.display = 'none';
      stepSuccess.style.display = 'block';

      const refEl = document.getElementById('success-ref-id');
      if (refEl) refEl.textContent = data.submission_id ? data.submission_id.slice(0, 8).toUpperCase() : 'LU-REC';

      const payStatusEl = document.getElementById('success-payment-status');
      if (payStatusEl) {
        payStatusEl.innerHTML = `<span style="color:#166534; background:#DCFCE7; padding:6px 14px; border-radius:9999px; border:1px solid #86EFAC; font-weight:700;">✓ Application Received &bull; Under Free Editorial Review</span>`;
      }

      const vendorDashLink = stepSuccess.querySelector('a[href*="vendor.html"]');
      if (vendorDashLink) {
        vendorDashLink.href = safeAppUrl('/vendor.html');
      }

      // Auto-redirect to vendor portal after 5 seconds
      if (successRedirectTimer) {
        clearInterval(successRedirectTimer);
        successRedirectTimer = null;
      }
      let countdown = 5;
      const countdownEl = document.getElementById('success-redirect-countdown');
      if (countdownEl) {
        countdownEl.textContent = countdown;
      }
      successRedirectTimer = setInterval(() => {
        countdown--;
        if (countdownEl) countdownEl.textContent = Math.max(0, countdown);
        if (countdown <= 0) {
          clearInterval(successRedirectTimer);
          successRedirectTimer = null;
          window.location.href = safeAppUrl('/vendor.html');
        }
      }, 1000);

    } catch (err) {
      console.error(err);
      showError('Connection error. Please check your internet connection and try again.');
      btnSubmit.disabled = false;
      btnSubmit.textContent = 'Submit Application for Review (Free) ✓';
    }
  });
}

/* ========================================
   DIRECTORY PAGE — directory.html
   ======================================== */
async function initDirectory() {
  const grid        = document.getElementById('listings-grid');
  const resultsMeta = document.getElementById('results-meta');
  const searchInput = document.getElementById('search-input');
  const filterTabs  = document.querySelectorAll('.filter-tab');

  let listings;
  try {
    listings = await fetchListings();
  } catch (e) {
    console.error(e);
    renderFetchError(grid, resultsMeta, initDirectory);
    return;
  }

  let activeCategory = 'all';
  let searchQuery    = '';

  function render() {
    let filtered = sortListings(listings);
    if (activeCategory !== 'all') {
      filtered = filtered.filter(l => l.category === activeCategory);
    }
    if (searchQuery) {
      const q = searchQuery.toLowerCase();
      filtered = filtered.filter(l =>
        (l.name || '').toLowerCase().includes(q) ||
        (l.area || '').toLowerCase().includes(q) ||
        (l.description || '').toLowerCase().includes(q)
      );
    }

    if (!grid) return;
    grid.innerHTML = '';
    if (filtered.length === 0) {
      grid.innerHTML = `
        <div class="no-results">
          <div class="no-results-emoji">🔍</div>
          <h3>Nothing found</h3>
          <p>Try a different search</p>
        </div>`;
      if (resultsMeta) resultsMeta.textContent = 'No results';
      return;
    }

    filtered.forEach(l => grid.appendChild(buildCard(l)));
    if (resultsMeta) {
      resultsMeta.innerHTML = `Showing <strong>${filtered.length}</strong> listings`;
    }
  }

  filterTabs.forEach(tab => {
    tab.addEventListener('click', () => {
      filterTabs.forEach(t => {
        t.classList.remove('active');
        t.setAttribute('aria-selected', 'false');
      });
      tab.classList.add('active');
      tab.setAttribute('aria-selected', 'true');
      activeCategory = tab.dataset.category;
      render();
    });
  });

  if (searchInput) {
    searchInput.addEventListener('input', e => {
      searchQuery = e.target.value.trim();
      render();
    });
  }

  const params = new URLSearchParams(window.location.search);
  const catParam = params.get('category');
  if (catParam) {
    const tab = Array.from(filterTabs).find(t => t.dataset.category === catParam);
    if (tab) { tab.click(); return; }
  }

  render();
}

/* ========================================
   LISTING DETAIL PAGE — listing.html
   ======================================== */
function initListingHeroCarousel(listing, meta) {
  const track     = document.getElementById('listing-carousel-track');
  const btnPrev   = document.getElementById('carousel-prev');
  const btnNext   = document.getElementById('carousel-next');
  const dotsWrap  = document.getElementById('carousel-dots');
  const counterEl = document.getElementById('carousel-counter');

  if (!track) return;

  let rawPhotos = [];
  if (Array.isArray(listing.photos) && listing.photos.length > 0) {
    rawPhotos = listing.photos.filter(Boolean);
  } else if (Array.isArray(listing.images) && listing.images.length > 0) {
    rawPhotos = listing.images.filter(Boolean);
  } else if (listing.image) {
    rawPhotos = [listing.image];
  }
  const photos = rawPhotos.map(sanitizeUrl).filter(Boolean);
  const safeEmoji = escapeHtml((meta && meta.emoji) || '📍');
  const safeName = escapeHtml((listing && listing.name) || 'Listing');

  track.innerHTML = '';

  if (photos.length === 0) {
    track.innerHTML = `
      <div class="carousel-slide">
        <span class="listing-hero-emoji">${safeEmoji}</span>
      </div>`;
    if (btnPrev) btnPrev.classList.add('hidden');
    if (btnNext) btnNext.classList.add('hidden');
    if (dotsWrap) dotsWrap.classList.add('hidden');
    if (counterEl) counterEl.classList.add('hidden');
    return;
  }

  photos.forEach((src, idx) => {
    const slide = document.createElement('div');
    slide.className = 'carousel-slide';
    slide.setAttribute('data-index', idx);
    slide.innerHTML = `
      <img src="${escapeHtml(src)}" alt="${safeName} - Photo ${idx + 1}" class="listing-hero-photo" loading="${idx === 0 ? 'eager' : 'lazy'}" onerror="this.style.display='none'; this.nextElementSibling.style.display='block';">
      <span class="listing-hero-emoji" style="display:none;">${safeEmoji}</span>
    `;
    track.appendChild(slide);
  });

  const total = photos.length;

  if (total <= 1) {
    if (btnPrev) btnPrev.classList.add('hidden');
    if (btnNext) btnNext.classList.add('hidden');
    if (dotsWrap) dotsWrap.classList.add('hidden');
    if (counterEl) counterEl.classList.add('hidden');
    return;
  }

  if (btnPrev) btnPrev.classList.remove('hidden');
  if (btnNext) btnNext.classList.remove('hidden');
  if (dotsWrap) dotsWrap.classList.remove('hidden');
  if (counterEl) counterEl.classList.remove('hidden');

  if (dotsWrap) {
    dotsWrap.innerHTML = '';
    for (let i = 0; i < total; i++) {
      const dot = document.createElement('button');
      dot.type = 'button';
      dot.className = `carousel-dot ${i === 0 ? 'active' : ''}`;
      dot.setAttribute('aria-label', `View photo ${i + 1} of ${total}`);
      dot.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        goToSlide(i);
      });
      dotsWrap.appendChild(dot);
    }
  }

  let currentIndex = 0;

  function updateCarouselUI(idx) {
    currentIndex = Math.max(0, Math.min(idx, total - 1));
    if (counterEl) {
      counterEl.textContent = `${currentIndex + 1} / ${total}`;
    }
    if (dotsWrap) {
      const allDots = dotsWrap.querySelectorAll('.carousel-dot');
      allDots.forEach((d, i) => d.classList.toggle('active', i === currentIndex));
    }
  }

  function goToSlide(idx) {
    const targetIdx = Math.max(0, Math.min(idx, total - 1));
    const slideWidth = track.clientWidth || track.offsetWidth;
    track.scrollTo({ left: targetIdx * slideWidth, behavior: 'smooth' });
    updateCarouselUI(targetIdx);
  }

  if (btnPrev) {
    btnPrev.onclick = (e) => {
      e.preventDefault();
      e.stopPropagation();
      const prevIdx = currentIndex === 0 ? total - 1 : currentIndex - 1;
      goToSlide(prevIdx);
    };
  }

  if (btnNext) {
    btnNext.onclick = (e) => {
      e.preventDefault();
      e.stopPropagation();
      const nextIdx = currentIndex === total - 1 ? 0 : currentIndex + 1;
      goToSlide(nextIdx);
    };
  }

  track.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowLeft') {
      e.preventDefault();
      goToSlide(currentIndex === 0 ? total - 1 : currentIndex - 1);
    } else if (e.key === 'ArrowRight') {
      e.preventDefault();
      goToSlide(currentIndex === total - 1 ? 0 : currentIndex + 1);
    }
  });

  let scrollTimeout;
  track.addEventListener('scroll', () => {
    clearTimeout(scrollTimeout);
    scrollTimeout = setTimeout(() => {
      const slideWidth = track.clientWidth || track.offsetWidth || 1;
      const detected = Math.round(track.scrollLeft / slideWidth);
      if (detected !== currentIndex) {
        updateCarouselUI(detected);
      }
    }, 40);
  }, { passive: true });

  updateCarouselUI(0);
}

async function initListing() {
  const params = new URLSearchParams(window.location.search);
  const id = params.get('id') || params.get('slug');
  if (!id) { window.location.href = safeAppUrl('/directory.html'); return; }

  let listings;
  try {
    listings = await fetchListings();
  } catch (e) {
    console.error('Failed to load listing:', e);
    const nameEl = document.getElementById('listing-name');
    const descEl = document.getElementById('listing-desc');
    if (nameEl) nameEl.textContent = 'Unable to load listing';
    if (descEl) {
      descEl.innerHTML = '';
      const msg = document.createElement('span');
      msg.textContent = 'Could not load this business right now. Please check your connection and try again. ';
      const retryBtn = document.createElement('button');
      retryBtn.type = 'button';
      retryBtn.className = 'btn-modal-next';
      retryBtn.style.marginRight = '10px';
      retryBtn.textContent = 'Retry';
      retryBtn.addEventListener('click', initListing);
      const backLink = document.createElement('a');
      backLink.href = safeAppUrl('/directory.html');
      backLink.textContent = 'Back to Directory';
      descEl.appendChild(msg);
      descEl.appendChild(document.createElement('br'));
      descEl.appendChild(document.createElement('br'));
      descEl.appendChild(retryBtn);
      descEl.appendChild(backLink);
    }
    return;
  }

  const listing = listings.find(l => l.id === id || (l.slug && l.slug === id));
  if (!listing) { window.location.href = safeAppUrl('/directory.html'); return; }

  if (typeof window.loadReviews === 'function' && listing.id && listing.id !== id) {
    window.loadReviews(listing.id);
  }

  const meta = formatCategoryMeta(listing.category);

  const cleanName = decodeHtmlEntities(listing.name || '');
  const cleanArea = decodeHtmlEntities(listing.area || '');
  const cleanPrice = decodeHtmlEntities(listing.priceRange || '');
  const cleanDesc = decodeHtmlEntities(listing.description || '');

  document.title = `${cleanName} — Lagos Updates Directory`;

  initListingHeroCarousel(listing, meta);

  const nameEl = document.getElementById('listing-name');
  if (nameEl) nameEl.textContent = cleanName;

  const areaEl = document.getElementById('listing-area');
  if (areaEl) areaEl.textContent = cleanArea;

  const priceEl = document.getElementById('listing-price');
  if (priceEl) priceEl.textContent = cleanPrice || 'On Request';

  const catEl = document.getElementById('listing-category');
  if (catEl) catEl.textContent = meta.label;

  const descEl = document.getElementById('listing-desc');
  if (descEl) descEl.textContent = cleanDesc;

  const ratingEl = document.getElementById('listing-rating');
  if (ratingEl) ratingEl.textContent = decodeHtmlEntities(listing.rating || '') || (listing.verified ? 'Verified' : 'New');

  const verifiedEl = document.getElementById('listing-verified');
  if (verifiedEl) verifiedEl.classList.toggle('hidden', !listing.verified);

  // Info Grid Elements
  const areaInfo = document.getElementById('listing-area-info');
  if (areaInfo) areaInfo.textContent = `${cleanArea}, Lagos`;

  const priceInfo = document.getElementById('listing-price-info');
  if (priceInfo) priceInfo.textContent = cleanPrice || 'On Request';

  const catInfo = document.getElementById('listing-category-info');
  if (catInfo) catInfo.textContent = `${meta.emoji} ${meta.label}`;

  const statusInfo = document.getElementById('listing-status-info');
  if (statusInfo) {
    statusInfo.textContent = listing.verified ? '✓ Verified by Lagos Updates' : 'Active Listing';
    statusInfo.style.color = listing.verified ? '#008A05' : 'inherit';
  }

  // Views Counter (Jiji-style impression tracking)
  const viewsEl = document.getElementById('listing-views-num');
  let currentViews = Number(listing.views_count ?? 0);
  if (!Number.isFinite(currentViews) || currentViews < 0) currentViews = 0;
  if (viewsEl) viewsEl.textContent = currentViews.toLocaleString();

  const sessionKey = 'viewed_spot_' + listing.id;
  if (!sessionStorage.getItem(sessionKey)) {
    sessionStorage.setItem(sessionKey, '1');
    fetch(safeAppUrl(`/api/listings/${encodeURIComponent(listing.id)}/view`), { method: 'POST' })
      .then(r => r.json())
      .then(d => {
        if (d && d.success && d.views_count && viewsEl) {
          viewsEl.textContent = Number(d.views_count).toLocaleString();
        }
      })
      .catch(() => {});
  }

  // Telemetry: track listing view
  if (typeof window.trackEvent === 'function') {
    window.trackEvent('listing_detail_viewed', {
      listing_id: listing.id,
      name: listing.name,
      category: listing.category,
      area: listing.area,
      promoted: Boolean(listing.promoted),
      verified: Boolean(listing.verified)
    });
  }

  const phoneBtn = document.getElementById('btn-phone');
  const waBtn    = document.getElementById('btn-whatsapp');
  const igBtn    = document.getElementById('btn-instagram');

  const waPreFill = encodeURIComponent(`Hello ${listing.name}, I found your business on Lagos Updates Directory and would like to inquire about your availability and rates.`);
  const waDigits = listing.whatsapp ? listing.whatsapp.replace(/[^0-9]/g, '') : '';

  if (phoneBtn) {
    const rawPhone = listing.phone || listing.whatsapp;
    if (rawPhone) {
      phoneBtn.href = `tel:${rawPhone}`;
      phoneBtn.style.display = 'inline-flex';
      phoneBtn.addEventListener('click', () => {
        if (typeof window.trackEvent === 'function') {
          window.trackEvent('lead_phone_call_clicked', { listing_id: listing.id, name: listing.name });
        }
      });
    } else {
      phoneBtn.style.display = 'none';
    }
  }

  if (waBtn) {
    if (waDigits) {
      waBtn.href = `https://wa.me/${waDigits}?text=${waPreFill}`;
      waBtn.style.display = 'inline-flex';
      waBtn.addEventListener('click', () => {
        if (typeof window.trackEvent === 'function') {
          window.trackEvent('lead_whatsapp_chat_clicked', {
            listing_id: listing.id,
            name: listing.name,
            category: listing.category,
            area: listing.area
          });
        }
      });
    } else {
      waBtn.style.display = 'none';
    }
  }

  if (igBtn) {
    const igHandle = (listing.instagram || '').replace(/^@+/, '').replace(/[^a-zA-Z0-9._]/g, '').trim();
    if (igHandle) {
      igBtn.href = `https://instagram.com/${encodeURIComponent(igHandle)}`;
      igBtn.style.display = 'inline-flex';
      igBtn.addEventListener('click', () => {
        if (typeof window.trackEvent === 'function') {
          window.trackEvent('lead_instagram_clicked', { listing_id: listing.id, name: listing.name });
        }
      });
    } else {
      igBtn.style.display = 'none';
    }
  }

  // Viral Sharing (WhatsApp + Copy Link)
  const shareWaBtn = document.getElementById('btn-share-wa');
  if (shareWaBtn) {
    const shareText = encodeURIComponent(`Check out ${listing.name} in ${listing.area}, Lagos on Lagos Updates Directory: ${window.location.href}`);
    shareWaBtn.href = `https://api.whatsapp.com/send?text=${shareText}`;
    shareWaBtn.addEventListener('click', () => {
      if (typeof window.trackEvent === 'function') {
        window.trackEvent('viral_share_whatsapp_clicked', { listing_id: listing.id, name: listing.name });
      }
    });
  }

  const copyBtn = document.getElementById('btn-copy-link');
  if (copyBtn) {
    copyBtn.addEventListener('click', () => {
      if (typeof window.trackEvent === 'function') {
        window.trackEvent('share_link_copied', { listing_id: listing.id });
      }
      navigator.clipboard.writeText(window.location.href).then(() => {
        const orig = copyBtn.textContent;
        copyBtn.textContent = '✓ Copied Link!';
        setTimeout(() => { copyBtn.textContent = orig; }, 2000);
      }).catch(() => {
        prompt('Copy this link:', window.location.href);
      });
    });
  }
}

/* ========================================
   ROUTER & INITIALIZATION
   ======================================== */
function syncStickyCategoryOffset() {
  const nav = document.querySelector('.nav');
  if (!nav) return;
  if (window.innerWidth <= 768) {
    const h = Math.ceil(nav.getBoundingClientRect().height);
    if (h > 0) {
      document.documentElement.style.setProperty('--mobile-nav-height', `${h}px`);
    }
  } else {
    document.documentElement.style.removeProperty('--mobile-nav-height');
  }
}

function syncVendorNavState() {
  const token = (window.LagosAuth && window.LagosAuth.getToken()) || localStorage.getItem('lagos_session_token') || localStorage.getItem('lagos_vendor_token');
  let user = null;
  try {
    user = (window.LagosAuth && window.LagosAuth.getUser()) || JSON.parse(localStorage.getItem('lagos_auth_user') || '{}');
  } catch (_) {}
  const vendorLinks = document.querySelectorAll('.nav-vendor-link');
  vendorLinks.forEach(link => {
    if (token) {
      const label = user && user.display_name ? `👤 ${user.display_name.split(' ')[0]}` : '👤 Dashboard';
      link.textContent = label;
      link.href = safeAppUrl('/vendor.html');
      link.classList.add('nav-vendor-active');
    } else {
      link.textContent = 'Sign In';
      link.href = safeAppUrl('/vendor.html');
      link.classList.remove('nav-vendor-active');
    }
  });
  syncStickyCategoryOffset();
}

document.addEventListener('DOMContentLoaded', () => {
  const yr = document.getElementById('footer-year');
  if (yr) yr.textContent = new Date().getFullYear();

  syncVendorNavState();
  syncStickyCategoryOffset();

  window.addEventListener('resize', syncStickyCategoryOffset);
  const navEl = document.querySelector('.nav');
  if (navEl && typeof ResizeObserver === 'function') {
    const ro = new ResizeObserver(syncStickyCategoryOffset);
    ro.observe(navEl);
  }

  if (window.LagosAuth && typeof window.LagosAuth.onAuthStateChanged === 'function') {
    window.LagosAuth.onAuthStateChanged(() => syncVendorNavState());
  }

  const page = document.body.dataset.page;
  if (page === 'home')      initHome();
  if (page === 'directory') initDirectory();
  if (page === 'listing')   initListing();

  initBusinessModal();

  // URL triggers to auto-launch the List Business modal
  function checkUrlModalTrigger() {
    const urlParams = new URLSearchParams(window.location.search);
    if (urlParams.get('action') === 'list_business' || window.location.hash === '#list-modal' || window.location.hash === '#list-business') {
      setTimeout(() => {
        const backdrop = document.getElementById('business-modal-backdrop');
        const btn = document.getElementById('btn-open-list-modal');
        if (btn && (!backdrop || !backdrop.classList.contains('open'))) {
          btn.click();
        }
      }, 150);
    }
  }

  document.querySelectorAll('a[href="#list-business"]').forEach(link => {
    link.addEventListener('click', (e) => {
      const backdrop = document.getElementById('business-modal-backdrop');
      const btn = document.getElementById('btn-open-list-modal');
      if (btn) {
        e.preventDefault();
        if (!backdrop || !backdrop.classList.contains('open')) btn.click();
      }
    });
  });

  checkUrlModalTrigger();
  window.addEventListener('hashchange', checkUrlModalTrigger);
});
