/** Real catalog and token-linked order selection; tokens stay out of API URLs. */
let MAX_TESTERS = Number(document.querySelector('meta[name="tester-selection-count"]').content);
if (!Number.isInteger(MAX_TESTERS) || MAX_TESTERS < 1 || MAX_TESTERS > 498) throw new Error('Invalid tester count');
const PAGE_SIZE = 24;
let PERFUMES = [];
const productsByPid = new Map();
const detailCache = new Map();
const detailRequests = new Map();
const unavailablePids = new Set();
const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const farsiNumber = n => Number(n).toLocaleString('fa-IR');
const selected = [];
let recommendedPids = [];
let recommendedPidSet = new Set();
let recommendationRequestMade = false;
let forYouHintTimer;
let activeFilter = 'all';
const activeSeasons = new Set();
const activeAccords = new Set();
let accordLabels = {};
let accordOptions = [];
const SEASON_LABELS = { spring: 'بهار', summer: 'تابستان', autumn: 'پاییز', winter: 'زمستان' };
// Eligible, non-miniature products from the Sorrad categories, in storefront order.
const CATALOG_COLLECTIONS = new Map([
  ['charmer', {label: 'اغواگر', pids: new Set([
    '6085', '6409', '7263', '4380', '5257', '5811', '4406', '5805', '5042', '7691',
  ])}],
  ['wealth', {label: 'ثروت', pids: new Set([
    '5480', '7272', '5496', '7575', '6201', '6102', '5092', '7563', '4425', '6046', '5860', '6839',
  ])}],
  ['long-lasting', {label: 'ماندگارترین', pids: new Set([
    '6072', '5480', '7292', '6185', '6102', '7634', '6114', '6389', '7768', '7301', '6183',
  ])}],
]);
let query = '';
let toastTimer;
let lastFocus = null;
let perfumeId = null;
let perfumeReturnFocus = null;
let perfumePreviousOverflow = '';
let perfumeCloseTimer;
let perfumeRequestVersion = 0;
let catalogState = 'loading';
let catalogLoading = false;
let visibleCount = PAGE_SIZE;
let filteredProducts = [];
const PLACEHOLDER = '/frontend/assets/perfume-placeholder.svg';
const selectionToken = (() => {
  try { return /^\/([A-Za-z0-9_-]{18})\/?$/.exec(decodeURIComponent(location.pathname))?.[1] || ''; }
  catch { return ''; }
})();
const isSelectionPage = Boolean(selectionToken);
const isQuestionnaireSelection = isSelectionPage && document.body.dataset.selectionMode === 'production';
let selectionState = isSelectionPage ? 'loading' : 'preview';
let questionnaireSelection = null;
let fixedPids = [];
let excludedCatalogPids = new Set();
let flowBusy = false;
let submitBusy = false;
let contextBusy = false;
let submissionPids = null;
let submittedNames = [];
let selectionDeadline = 0;
let selectionExpiryTimer;
let selectionCountdownInterval;
const selectionCountdowns = $$('.selection-countdown');
const countdownNumber = new Intl.NumberFormat('fa-IR', { minimumIntegerDigits: 2, useGrouping: false });
const deadlinePassed = () => isSelectionPage && performance.now() >= selectionDeadline;
const canEditSelection = () => ['pending', 'preview'].includes(selectionState) && !submitBusy && !deadlinePassed()
  && (!isQuestionnaireSelection || (!flowBusy && !contextBusy
    && ['customer_selection', 'confirmation'].includes(questionnaireSelection?.flow_stage)));

function escapeHtml(str) {
  return String(str ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
}

function normalizeSearch(value) {
  return String(value ?? '').normalize('NFKC').toLowerCase()
    .replace(/[يى]/g, 'ی').replace(/ك/g, 'ک')
    .replace(/[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed\u0640]/g, '')
    .replace(/[\s\u200c\u200d]+/g, ' ').trim();
}

function safeImageUrl(value) {
  if (typeof value !== 'string' || /[\s\\\u0000-\u001f]/.test(value)) return '';
  try {
    const url = new URL(value);
    if (url.protocol !== 'https:' || url.username || url.password || url.port || !url.hostname.includes('.') || /^[\d.]+$/.test(url.hostname) || url.hostname.startsWith('[') || /(^|\.)(localhost|local|internal)$/.test(url.hostname)) return '';
    return url.href;
  } catch { return ''; }
}

function productImage(item, alt = '') {
  return `<img src="${escapeHtml(safeImageUrl(item.imageUrl) || PLACEHOLDER)}" alt="${escapeHtml(alt)}" data-product-image loading="lazy" decoding="async" referrerpolicy="no-referrer" />`;
}

const selectedHas = pid => selected.includes(String(pid));
const fixedHas = pid => excludedCatalogPids.has(String(pid));
function getProduct(pid) { return productsByPid.get(String(pid)); }
function displayName(item) { return String(item.name || '').split('|')[0].trim(); }

function catalogProducts() {
  return excludedCatalogPids.size ? PERFUMES.filter(product => !fixedHas(product.pid)) : PERFUMES;
}

async function apiJson(url, options = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 15000);
  try {
    const response = await fetch(url, { ...options, signal: controller.signal, cache: 'no-store', headers: { Accept: 'application/json', ...options.headers } });
    if (!response.ok) {
      const error = new Error('API request failed');
      error.status = response.status;
      try {
        const body = await response.json();
        error.code = body.detail?.code;
        if (typeof body.detail?.message === 'string') error.message = body.detail.message;
      } catch { /* Keep the generic error if the response is not JSON. */ }
      throw error;
    }
    return await response.json();
  } finally { clearTimeout(timer); }
}

function showCatalogState(state) {
  catalogState = state;
  const status = $('#catalogStatus');
  status.hidden = state === 'ready';
  $('#productGrid').hidden = state !== 'ready';
  $('#catalogMore').hidden = true;
  $('#emptyResults').hidden = true;
  $('#productGrid').setAttribute('aria-busy', String(state === 'loading'));
  const messages = {
    loading: ['در حال دریافت رایحه‌ها', 'کاتالوگ عطرهای قابل انتخاب در حال بارگذاری است.'],
    error: ['دریافت کاتالوگ ممکن نشد', 'اتصال را بررسی کنید و دوباره تلاش کنید.'],
    empty: ['فعلاً عطری برای انتخاب موجود نیست', 'پس از به‌روزرسانی موجودی دوباره سر بزنید.'],
  };
  if (messages[state]) {
    const [title, message] = messages[state];
    status.innerHTML = `<strong>${title}</strong><p>${message}</p>${state === 'error' ? '<button type="button" id="retryCatalog">تلاش دوباره</button>' : ''}`;
    $('#resultCount').textContent = state === 'loading' ? 'در حال دریافت…' : state === 'empty' ? '۰ رایحه' : '—';
  }
}

async function loadCatalog() {
  if (catalogLoading) return;
  catalogLoading = true;
  showCatalogState('loading');
  try {
    const data = await apiJson('/api/tester/catalog');
    if (!Array.isArray(data.products) || data.total !== data.products.length) throw new Error('Invalid catalog');
    const products = data.products.map(raw => {
      if ((typeof raw.pid !== 'string' && !Number.isSafeInteger(raw.pid)) || String(raw.pid).trim() === '') throw new Error('Invalid pid');
      const searchText = normalizeSearch([raw.name, raw.label, raw.fragranticaName, raw.englishName, raw.brand, raw.sourceBrand, raw.season, raw.scent].join(' '));
      return { ...raw, pid: String(raw.pid), searchText, searchCompact: searchText.replaceAll(' ', ''),
        seasonKeys: Array.isArray(raw.seasonKeys) ? raw.seasonKeys.filter(key => Object.hasOwn(SEASON_LABELS, key)) : [],
        accordKeys: Array.isArray(raw.accordKeys) ? raw.accordKeys.filter(key => typeof key === 'string' && key.trim()) : [] };
    });
    const previousSelections = [...fixedPids, ...selected].map(getProduct).filter(Boolean);
    productsByPid.clear();
    products.forEach(product => productsByPid.set(product.pid, product));
    previousSelections.forEach(product => {
      if (!productsByPid.has(product.pid)) { productsByPid.set(product.pid, product); unavailablePids.add(product.pid); }
    });
    PERFUMES = products;
    accordLabels = data.accordLabels;
    refreshAccordOptions();
    renderSeasonOptions();
    showCatalogState(products.length ? 'ready' : 'empty');
    renderCatalog();
    renderSelection();
  } catch {
    showCatalogState('error');
  } finally { catalogLoading = false; }
}

function cardTemplate(item) {
  const isSelected = selectedHas(item.pid);
  const isFull = !canEditSelection() || ((selected.length >= MAX_TESTERS || unavailablePids.has(item.pid)) && !isSelected);
  const action = isSelected ? 'انتخاب شده · حذف' : unavailablePids.has(item.pid) ? 'فعلاً ناموجود' : isFull ? 'ظرفیت تکمیل شده' : 'افزودن به تسترها';
  const actionLabel = `${isSelected ? 'حذف' : 'افزودن'} ${item.name} ${isSelected ? 'از' : 'به'} انتخاب‌ها`;
  return `<article class="product-card ${isSelected ? 'is-selected' : ''}" data-id="${escapeHtml(item.pid)}" tabindex="0" aria-haspopup="dialog" aria-controls="perfumeDialog" aria-label="مشاهده جزئیات ${escapeHtml(item.name)}">
    <div class="product-visual">
      ${unavailablePids.has(item.pid) ? '<span class="product-tag">ناموجود</span>' : ''}
      <span class="product-selected-mark" aria-label="انتخاب شده"><svg class="ico"><use href="#i-check"/></svg></span>
      ${productImage(item, item.imageUrl ? item.name : 'تصویر عطر موجود نیست')}
    </div>
    <div class="product-body">
      <div class="product-brand" dir="auto">${escapeHtml(item.brand || 'برند نامشخص')}</div>
      <h3 class="product-name" title="${escapeHtml(item.name)}">${escapeHtml(displayName(item))}</h3>
      <div class="product-details">
        <div class="product-detail"><span class="product-detail-label">جنسیت</span><span class="product-detail-value">${escapeHtml(item.gender || 'نامشخص')}</span></div>
        <div class="product-detail"><span class="product-detail-label">مناسب فصل</span><span class="product-detail-value">${escapeHtml(item.season || 'نامشخص')}</span></div>
        <div class="product-detail"><span class="product-detail-label">رایحه</span><span class="product-detail-value">${escapeHtml(item.scent || 'نامشخص')}</span></div>
      </div>
      <button class="product-button" data-toggle="${escapeHtml(item.pid)}" type="button" aria-label="${escapeHtml(actionLabel)}" aria-pressed="${isSelected}" ${isFull ? 'disabled' : ''}>
        <svg class="ico"><use href="#${isSelected ? 'i-check' : 'i-plus'}"/></svg>
        ${action}
      </button>
    </div>
  </article>`;
}

function appendProducts() {
  const grid = $('#productGrid');
  const start = grid.children.length;
  grid.insertAdjacentHTML('beforeend', filteredProducts.slice(start, visibleCount).map(cardTemplate).join(''));
  $('#catalogMore').hidden = visibleCount >= filteredProducts.length;
}

function renderCatalog(reset = true) {
  if (catalogState !== 'ready') return;
  if (reset) visibleCount = PAGE_SIZE;
  const normalized = normalizeSearch(query);
  const compact = normalized.replaceAll(' ', '');
  const tokens = normalized.split(' ').filter(Boolean);
  const filterPids = activeFilter === 'forYou' ? recommendedPidSet : CATALOG_COLLECTIONS.get(activeFilter)?.pids;
  filteredProducts = catalogProducts().filter(p => (activeFilter === 'all'
    || (filterPids ? filterPids.has(p.pid) : p.genderGroup === activeFilter))
    && (!activeSeasons.size || p.seasonKeys.some(key => activeSeasons.has(key)))
    && (!activeAccords.size || p.accordKeys.some(key => activeAccords.has(key)))
    && (!normalized || tokens.every(token => p.searchText.includes(token)) || p.searchCompact.includes(compact)));
  if (filterPids) {
    const rank = new Map(Array.from(filterPids, (pid, i) => [pid, i]));
    filteredProducts.sort((a, b) => rank.get(a.pid) - rank.get(b.pid));
  }
  $('#productGrid').innerHTML = '';
  appendProducts();
  $('#emptyResults').hidden = filteredProducts.length > 0;
  $('#resultCount').textContent = `${farsiNumber(filteredProducts.length)} رایحه`;
  $('#clearSearch').hidden = query.length === 0;
  $$('.pill').forEach(btn => {
    const active = btn.dataset.filter === activeFilter;
    btn.classList.toggle('is-active', active);
    btn.setAttribute('aria-pressed', String(active));
  });
  renderActiveFilters();
}

function refreshAccordOptions() {
  const keys = new Set(catalogProducts().flatMap(product => product.accordKeys));
  accordOptions = [...keys].map(key => ({key, label: typeof accordLabels?.[key] === 'string' ? accordLabels[key] : key}))
    .sort((a, b) => a.label.localeCompare(b.label, 'fa'));
  renderAccordOptions();
}

function renderAccordOptions() {
  const search = normalizeSearch($('#accordSearch').value);
  const options = accordOptions.filter(option => normalizeSearch(`${option.label} ${option.key}`).includes(search));
  $('#accordOptions').innerHTML = options.map(({ key, label }) => `<label class="accord-option"><input type="checkbox" value="${escapeHtml(key)}" ${activeAccords.has(key) ? 'checked' : ''} /><span>${escapeHtml(label)} <small class="accord-original" dir="ltr">(${escapeHtml(key)})</small></span></label>`).join('');
  $('#accordEmpty').hidden = options.length > 0;
}

function renderSeasonOptions() {
  $$('#seasonOptions input').forEach(input => { input.checked = activeSeasons.has(input.value); });
  $('#seasonFilterCount').textContent = activeSeasons.size ? farsiNumber(activeSeasons.size) : '';
}

function renderActiveFilters() {
  const tags = [];
  if (query) tags.push(['query', '', `جست‌وجو: ${query}`]);
  if (activeFilter !== 'all') {
    const label = activeFilter === 'forYou' ? 'برای تو' : CATALOG_COLLECTIONS.get(activeFilter)?.label || activeFilter;
    tags.push(['pill', '', label]);
  }
  activeSeasons.forEach(key => tags.push(['season', key, SEASON_LABELS[key] || key]));
  activeAccords.forEach(key => tags.push(['accord', key, accordOptions.find(option => option.key === key)?.label || key]));
  $('#activeCatalogFilters').hidden = tags.length === 0;
  $('#activeFilterTags').innerHTML = tags.map(([group, key, label]) => `<button type="button" class="active-filter-tag" data-clear-group="${group}" data-clear-key="${escapeHtml(key)}" aria-label="حذف فیلتر ${escapeHtml(label)}">${escapeHtml(label)} <span aria-hidden="true">×</span></button>`).join('');
  renderSeasonOptions();
  $('#accordFilterCount').textContent = activeAccords.size ? farsiNumber(activeAccords.size) : '';
  $$('#accordOptions input').forEach(input => { input.checked = activeAccords.has(input.value); });
}

function resetCatalogFilters() {
  activeFilter = 'all'; activeSeasons.clear(); activeAccords.clear(); query = '';
  $('#searchInput').value = ''; $('#accordSearch').value = '';
  $('#seasonFilter').open = false;
  $('#accordFilter').open = false;
  renderSeasonOptions(); renderAccordOptions(); renderActiveFilters(); renderCatalog();
}

function selectedRowTemplate(item) {
  return `<div class="selected-item">
    <div class="selected-thumb">${productImage(item)}</div>
    <div class="selected-info"><strong>${escapeHtml(displayName(item))}</strong><span dir="auto">${escapeHtml(item.brand || 'برند نامشخص')}</span></div>
    <button type="button" class="remove-selected" data-remove="${escapeHtml(item.pid)}" ${canEditSelection() ? '' : 'disabled'} aria-label="حذف ${escapeHtml(item.name)} از انتخاب‌ها"><svg class="ico"><use href="#i-x"/></svg></button>
  </div>`;
}

function selectedListTemplate() {
  if (!selected.length) return `<div class="selection-empty"><div class="selection-empty-icon"><svg class="ico"><use href="#i-bag"/></svg></div><strong>هنوز عطری انتخاب نکردی!</strong><p>عطرهایی که دوست داری رو از گرید به جعبه‌ات اضافه کن.</p></div>`;
  return selected.map(id => selectedRowTemplate(getProduct(id))).join('');
}

function renderSelection() {
  const n = selected.length;
  const capacity = selectionState === 'submitted' ? submittedNames.length : MAX_TESTERS;
  const remaining = Math.max(0, capacity - n);
  $('#headerSelected').textContent = farsiNumber(n);
  $('#asideCount').textContent = farsiNumber(n);
  $('#mobileCount').textContent = farsiNumber(n);
  $('#remainingLabel').textContent = n === capacity ? 'جعبه تکمیل شد ✦' : `${farsiNumber(remaining)} جای خالی`;
  $('#mobileRemaining').textContent = n === capacity ? 'آماده مرور انتخاب‌ها' : `${farsiNumber(remaining)} انتخاب باقی‌مانده`;
  $('#finalizeHint').textContent = n === capacity ? `عالی! هر ${farsiNumber(capacity)} رایحه رو انتخاب کردی.` : `برای ادامه، ${farsiNumber(remaining)} عطر دیگه انتخاب کن.`;
  $('#finalizeButton').disabled = n !== MAX_TESTERS || selectionState !== 'pending' || submitBusy || deadlinePassed();
  $('#mobileFinalize').disabled = $('#finalizeButton').disabled;
  if (selectionState === 'preview') $('#finalizeHint').textContent = 'برای ثبت واقعی، لینک اختصاصی پیامک را باز کنید.';
  $('#selectedList').innerHTML = selectedListTemplate();
  $('#drawerContent').innerHTML = `<div class="selection-subheading"><strong>رایحه‌های انتخاب‌شده</strong><span>${farsiNumber(remaining)} جای خالی</span></div><div class="selected-list">${selectedListTemplate()}</div>`;
  $('#progressTrack').innerHTML = Array.from({ length: capacity }, (_, i) => `<span class="${i < n?'active':''}"></span>`).join('');
  $('#progressTrack').setAttribute('aria-valuemax', String(capacity));
  $('#progressTrack').setAttribute('aria-valuenow', String(n));
  syncPerfumeSelection();
}

function showToast(message) {
  const toast = $('#toast');
  toast.textContent = message;
  toast.classList.add('show');
  window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => toast.classList.remove('show'), 2100);
}
function cleanText(text) {
  return text.replace(/[^آ-یءؤئ۰-۹0-9 ]/g, '');
}
function toggleProduct(id) {
  if (!canEditSelection()) return;
  id = String(id);
  const item = getProduct(id);
  if (!item || fixedHas(id)) return;
  const i = selected.indexOf(id);
  if (isQuestionnaireSelection) {
    if (i < 0 && (selected.length >= MAX_TESTERS || unavailablePids.has(id))) return;
    void saveDraft(i < 0 ? [...selected, id] : selected.filter(pid => pid !== id), id, i < 0);
    return;
  }
  if (i >= 0) {
    selected.splice(i, 1);
    showToast(`«${cleanText(item.name).trimEnd()}» از جعبه انتخاب حذف شد.`);
  } else if (selected.length < MAX_TESTERS && !unavailablePids.has(id)) {
    selected.push(id);
    showToast(`«${cleanText(item.name).trimEnd()}» به جعبه انتخاب اضافه شد.`);
  } else {
    showToast(`هر سفارش فقط شامل ${farsiNumber(MAX_TESTERS)} تستر است`);
  }
  renderCatalog(false);
  renderSelection();
  if ($('#perfumeDialog').open) {
    $('#perfumeSelect').focus({preventScroll:true});
  } else if (!$('#mobileDrawer').classList.contains('is-open')) {
    const button = $(`[data-toggle="${CSS.escape(id)}"]`);
    button?.focus({preventScroll:true});
  }
  if (i < 0 && selectedHas(id)) {
    $('#productGrid').dispatchEvent(new CustomEvent('tester:product-added', {detail: id}));
  }
}

async function saveDraft(pids, id, adding) {
  const focusInReview = $('#packReviewCards').contains(document.activeElement);
  const focusInDetail = $('#perfumeDialog').open;
  setSubmissionFeedback('');
  flowBusy = true;
  updateSelectionPage();
  try {
    applySelectionContext(await selectionApi('draft', {pids, revision: questionnaireSelection.flow_revision}));
    if (adding && selectedHas(id) && selectionState === 'pending') {
      $('#productGrid').dispatchEvent(new CustomEvent('tester:product-added', {detail: id}));
    }
  } catch (error) {
    await recoverFlowContext();
    const message = error.status ? error.message : 'ذخیرهٔ انتخاب ممکن نشد. دوباره تلاش کن.';
    if (focusInReview) setSubmissionFeedback(message);
    else showToast(message);
    if (error.code === 'products_unavailable' && selectionState === 'pending') await loadCatalog();
  } finally {
    flowBusy = false;
    updateSelectionPage();
    if (selectionState === 'pending') {
      if (focusInReview && $('#packReviewDialog').open) {
        ($('[data-remove]:enabled', $('#packReviewCards')) || $('#packReviewCards')).focus({preventScroll:true});
      } else if (focusInDetail && $('#perfumeDialog').open) {
        $('#perfumeSelect').focus({preventScroll:true});
      } else {
        $(`[data-toggle="${CSS.escape(id)}"]`)?.focus({preventScroll:true});
      }
    }
  }
}

function accordsTemplate(accords) {
  const valid = (Array.isArray(accords) ? accords : [])
    .filter(accord => accord?.name && Number.isFinite(Number(accord.strength)) && Number(accord.strength) > 0)
    .slice().sort((a, b) => Number(b.strength) - Number(a.strength));
  if (!valid.length) return '<p class="pd-empty">اطلاعات رایحه‌ها هنوز موجود نیست.</p>';
  return `<ul class="pd-accords">${valid.map(accord => {
    const strength = Number(accord.strength);
    const color = /^#(?:[0-9a-f]{3}|[0-9a-f]{6})$/i.test(accord.color) ? accord.color : '#c9a961';
    return `<li class="pd-accord" style="--strength:${Math.min(100, strength)}%;--accord-color:${color}">
      <span class="pd-accord-name">${escapeHtml(accord.name)} <small class="accord-original" dir="ltr">(${escapeHtml(accord.originalName || accord.name)})</small></span><small class="pd-accord-strength">${farsiNumber(strength)}٪</small>
    </li>`;
  }).join('')}</ul>`;
}

function notesTemplate(item) {
  const groups = [['notesTop', 'نت‌های ابتدایی'], ['notesMiddle', 'نت‌های میانی'], ['notesBase', 'نت‌های پایه']];
  const content = groups.map(([field, label]) => {
    const notes = (Array.isArray(item[field]) ? item[field] : [])
      .filter(note => note?.name);
    if (!notes.length) return '';
    return `<section class="pd-note-group"><h4>${label}</h4><ul class="pd-note-list">${notes.map(note =>
      `<li class="pd-note">${safeImageUrl(note.image) ? `<img src="${escapeHtml(safeImageUrl(note.image))}" alt="" width="36" height="36" loading="lazy" decoding="async" referrerpolicy="no-referrer" />` : ''}<span>${escapeHtml(note.name)}</span></li>`
    ).join('')}</ul></section>`;
  }).join('');
  return content ? `<section><h3 class="pd-section-title">نت‌ها</h3><div class="pd-notes">${content}</div></section>` : '';
}

function meterTemplate(title, summary) {
  const labels = Array.isArray(summary?.scale) ? summary.scale : [];
  const level = summary?.level;
  const known = Number.isInteger(level) && level >= 1 && level <= labels.length;
  const label = known ? summary.label : 'نامشخص';
  return `<section class="pd-meter">
    <div class="pd-meter-head"><strong>${title}</strong><span>${escapeHtml(label)}</span></div>
    ${known ? `<div class="pd-meter-track" role="meter" aria-label="${title}" aria-valuemin="1" aria-valuemax="${labels.length}" aria-valuenow="${level}" aria-valuetext="${escapeHtml(label)}">
      ${labels.map((_, index) => `<i aria-hidden="true" class="${index < level ? 'is-active' : ''} ${index === level - 1 ? 'is-current' : ''}"></i>`).join('')}
    </div><div class="pd-meter-range" aria-hidden="true"><span>${escapeHtml(labels[0])}</span><span>${escapeHtml(labels.at(-1))}</span></div>` : ''}
  </section>`;
}

function descriptiveTagsTemplate(tags) {
  const valid = (Array.isArray(tags) ? tags : []).filter(tag => typeof tag?.label === 'string' && tag.label.trim());
  if (!valid.length) return '';
  return `<section class="pd-traits" aria-labelledby="perfumeTraitsTitle">
    <h3 class="pd-section-title" id="perfumeTraitsTitle">حال‌وهوای این عطر</h3>
    <ul class="pd-trait-list">${valid.map(tag => `<li class="pd-trait"><span dir="auto">${escapeHtml(tag.label)}</span></li>`).join('')}</ul>
  </section>`;
}

function renderPerfumeDetails(item) {
  const meta = [['جنسیت ', item.gender], ['فصل ', item.season], ['طبع ', item.scent]]
    .filter(([, value]) => value).map(([label, value]) => `<span><small>${label}</small>${escapeHtml(value)}</span>`).join('');
  $('#perfumeContent').dataset.state = 'ready';
  $('#perfumeContent').setAttribute('aria-busy', 'false');
  $('#perfumeContent').innerHTML = `
    <section class="pd-intro">
      <div class="pd-identity">
        <div class="pd-photo">${productImage(item, item.imageUrl ? item.name : 'تصویر عطر موجود نیست')}</div>
        <div class="pd-heading"><div class="pd-brand" dir="auto">${escapeHtml(item.brand || 'برند نامشخص')}</div>
          <h2 class="pd-title" id="perfumeTitle" title="${escapeHtml(item.name)}">${escapeHtml(displayName(item))}</h2>
          ${item.englishName ? `<div class="pd-english" dir="ltr">${escapeHtml(item.englishName)}</div>` : ''}
          ${item.year ? `<span class="pd-year">سال معرفی · ${escapeHtml(Number(item.year).toLocaleString('fa-IR', {useGrouping:false}))}</span>` : ''}
        </div>
      </div>
      ${meta ? `<div class="pd-meta">${meta}</div>` : ''}
      <div class="pd-meters">
        ${meterTemplate('ماندگاری', item.longevity)}
        ${meterTemplate('پخش بو', item.sillage)}
      </div>
      ${descriptiveTagsTemplate(item.descriptiveTags)}
    </section>
    <div class="pd-analysis">
      <section><h3 class="pd-section-title">رایحه‌های اصلی</h3><p class="pd-section-hint">هویت رایحه، از پررنگ‌ترین تا لطیف‌ترین</p>${accordsTemplate(item.mainAccords)}</section>
      ${notesTemplate(item)}
    </div>`;
}

function syncPerfumeSelection() {
  if (!$('#perfumeDialog').open || perfumeId === null) return;
  const item = getProduct(perfumeId);
  const fixed = fixedHas(perfumeId);
  const isSelected = fixed || selectedHas(perfumeId);
  const full = fixed || !canEditSelection() || ((selected.length >= MAX_TESTERS || unavailablePids.has(perfumeId)) && !isSelected);
  const button = $('#perfumeSelect');
  button.disabled = full;
  button.classList.toggle('is-selected', isSelected);
  button.setAttribute('aria-pressed', String(isSelected));
  button.setAttribute('aria-label', fixed ? 'در پک پیشنهادی' : `${isSelected ? 'حذف' : 'افزودن'} ${item.name} ${isSelected ? 'از انتخاب‌ها' : 'به تسترهای من'}`);
  button.innerHTML = `<svg class="ico" aria-hidden="true"><use href="#${isSelected ? 'i-check' : 'i-plus'}"/></svg>${fixed ? 'در پک پیشنهادی' : isSelected ? 'حذف از انتخاب‌ها' : unavailablePids.has(perfumeId) ? 'فعلاً قابل انتخاب نیست' : full ? `ظرفیت ${farsiNumber(MAX_TESTERS)} تستر تکمیل است` : 'افزودن به تسترهای من'}`;
  $('#perfumeSelectionStatus').textContent = `${isSelected ? 'در انتخاب‌های شما · ' : ''}${farsiNumber(selected.length)} از ${farsiNumber(MAX_TESTERS)} تستر انتخاب شده`;
}

function renderPerfumeState(item, state, unavailable = false) {
  const content = $('#perfumeContent');
  content.dataset.state = state;
  content.setAttribute('aria-busy', String(state === 'loading'));
  content.innerHTML = `<div class="catalog-status"><h2 class="pd-title" id="perfumeTitle">${escapeHtml(item.name)}</h2>
    <p>${state === 'loading' ? 'در حال دریافت جزئیات رایحه…' : unavailable ? 'این عطر دیگر در کاتالوگ قابل انتخاب نیست.' : 'دریافت جزئیات عطر ممکن نشد؛ دوباره تلاش کنید.'}</p>
    ${state === 'error' ? '<button type="button" id="retryPerfume">تلاش دوباره</button>' : ''}</div>`;
}

async function fetchPerfume(pid) {
  if (detailCache.has(pid)) return detailCache.get(pid);
  if (detailRequests.has(pid)) return detailRequests.get(pid);
  const request = apiJson(`/api/tester/perfumes/${encodeURIComponent(pid)}`).then(data => {
    if (String(data.pid) !== pid) throw new Error('Invalid perfume identity');
    detailCache.set(pid, data);
    return data;
  }).finally(() => detailRequests.delete(pid));
  detailRequests.set(pid, request);
  return request;
}

async function loadPerfumeDetails(pid) {
  const version = ++perfumeRequestVersion;
  const item = getProduct(pid);
  renderPerfumeState(item, 'loading');
  try {
    const detail = await fetchPerfume(pid);
    if (perfumeId !== pid || version !== perfumeRequestVersion || !$('#perfumeDialog').open || $('#perfumeDialog').classList.contains('is-closing')) return;
    const restoreFocus = $('#perfumeContent').contains(document.activeElement);
    if (unavailablePids.delete(pid)) renderCatalog(false);
    renderPerfumeDetails(detail);
    syncPerfumeSelection();
    if (restoreFocus) $('#perfumeContent').focus({preventScroll:true});
  } catch (error) {
    if (perfumeId !== pid || version !== perfumeRequestVersion || !$('#perfumeDialog').open || $('#perfumeDialog').classList.contains('is-closing')) return;
    if (error.status === 404) { unavailablePids.add(pid); renderCatalog(false); }
    renderPerfumeState(item, 'error', error.status === 404);
    syncPerfumeSelection();
  }
}

function openPerfume(id) {
  id = String(id);
  const item = getProduct(id);
  const dialog = $('#perfumeDialog');
  if (!item || dialog.open) return;
  perfumeId = id;
  perfumeReturnFocus = document.activeElement;
  perfumePreviousOverflow = document.body.style.overflow;
  renderPerfumeState(item, 'loading');
  dialog.showModal();
  document.body.style.overflow = 'hidden';
  syncPerfumeSelection();
  loadPerfumeDetails(id);
}

function closePerfume() {
  const dialog = $('#perfumeDialog');
  if (!dialog.open || dialog.classList.contains('is-closing')) return;
  dialog.classList.add('is-closing');
  const delay = matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 160;
  perfumeCloseTimer = setTimeout(() => {
    dialog.close();
    finishPerfumeClose();
  }, delay);
}

function finishPerfumeClose() {
  if (perfumeId === null) return;
  clearTimeout(perfumeCloseTimer);
  $('#perfumeDialog').classList.remove('is-closing');
  document.body.style.overflow = perfumePreviousOverflow;
  const target = perfumeReturnFocus?.isConnected ? perfumeReturnFocus : $(`.product-card[data-id="${CSS.escape(perfumeId)}"]`) || $('#searchInput');
  perfumeId = null;
  target?.focus({preventScroll:true});
}

function openDrawer() {
  if (!['pending', 'preview', 'submitting', 'uncertain'].includes(selectionState)) return;
  lastFocus = document.activeElement;
  $('#drawerBackdrop').hidden = false;
  const drawer = $('#mobileDrawer');
  drawer.inert = false;
  drawer.setAttribute('aria-hidden','false');
  drawer.classList.add('is-open');
  document.body.style.overflow = 'hidden';
  $('#closeDrawer').focus();
}
function closeDrawer() {
  const drawer = $('#mobileDrawer');
  drawer.classList.remove('is-open');
  drawer.setAttribute('aria-hidden','true');
  drawer.inert = true;
  $('#drawerBackdrop').hidden = true;
  document.body.style.overflow = '';
  lastFocus?.focus?.();
}
function openModal() {
  if (selected.length !== MAX_TESTERS || selectionState !== 'pending' || submitBusy || deadlinePassed()) return;
  if ($('#mobileDrawer').classList.contains('is-open')) closeDrawer();
  lastFocus = document.activeElement;
  $('#modalSelected').innerHTML = selected.map(id => `<li>${escapeHtml(getProduct(id).name)}</li>`).join('');
  $('#modalTitle').textContent = 'مرور نهایی انتخاب‌ها';
  $('#modalDescription').textContent = `این ${farsiNumber(MAX_TESTERS)} عطر برای پک تستر شما ثبت می‌شوند. پس از تأیید، امکان تغییر انتخاب‌ها وجود ندارد.`;
  $('#modalDone').textContent = 'تأیید و ثبت نهایی';
  $('#modalDone').disabled = false;
  $('#modalBack').hidden = false;
  $('#submissionMessage').hidden = true;
  $('#modalBackdrop').hidden = false;
  const modal = $('#demoModal');
  modal.inert = false;
  modal.setAttribute('aria-hidden','false');
  document.body.style.overflow = 'hidden';
  $('#closeModal').focus();
}
function closeModal() {
  if (submitBusy) return;
  $('#modalBackdrop').hidden = true;
  const modal = $('#demoModal');
  modal.inert = true;
  modal.setAttribute('aria-hidden','true');
  document.body.style.overflow = '';
  if (selectionState === 'submitted') $('#submittedTitle').focus({preventScroll:true});
  else lastFocus?.focus?.();
}

$('#productGrid').addEventListener('click', e => {
  const button = e.target.closest('[data-toggle]');
  if (button) {
    toggleProduct(button.dataset.toggle);
    return;
  }
  const card = e.target.closest('.product-card');
  if (card) {
    card.focus({preventScroll:true});
    openPerfume(card.dataset.id);
  }
});
$('#productGrid').addEventListener('keydown', event => {
  if (!event.target.matches('.product-card') || !['Enter', ' '].includes(event.key)) return;
  event.preventDefault();
  openPerfume(event.target.dataset.id);
});
$('#perfumeSelect').addEventListener('click', () => {
  if (perfumeId !== null) toggleProduct(perfumeId);
});
$('#closePerfume').addEventListener('click', closePerfume);
$('#perfumeContent').addEventListener('click', event => {
  if (event.target.closest('#retryPerfume') && perfumeId !== null) {
    loadPerfumeDetails(perfumeId);
    $('#perfumeContent').focus({preventScroll:true});
  }
});
$('#perfumeDialog').addEventListener('keydown', event => {
  if (event.key !== 'Tab') return;
  const controls = $$('button:not(:disabled), [tabindex="0"]', $('#perfumeDialog'));
  const first = controls[0];
  const last = controls.at(-1);
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
});
$('#perfumeDialog').addEventListener('cancel', event => {
  event.preventDefault();
  closePerfume();
});
$('#perfumeDialog').addEventListener('click', event => {
  const dialog = $('#perfumeDialog');
  const rect = dialog.getBoundingClientRect();
  const outside = event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom;
  if (event.target === dialog && outside) closePerfume();
});
$('#perfumeDialog').addEventListener('error', event => {
  if (event.target.matches('.pd-note img')) event.target.hidden = true;
}, true);
$('#perfumeDialog').addEventListener('close', () => {
  // The native close event can arrive after another perfume was already opened.
  if (!$('#perfumeDialog').open) finishPerfumeClose();
});
$('#selectedList').addEventListener('click', e => {
  const button = e.target.closest('[data-remove]');
  if (button) toggleProduct(button.dataset.remove);
});
$('#drawerContent').addEventListener('click', e => {
  const button = e.target.closest('[data-remove]');
  if (button) toggleProduct(button.dataset.remove);
});
$('#searchInput').addEventListener('input', e => { query = e.target.value; renderCatalog(); });
$('#clearSearch').addEventListener('click', () => { query = ''; $('#searchInput').value = ''; renderCatalog(); $('#searchInput').focus(); });
for (const [key, {label}] of CATALOG_COLLECTIONS) {
  $('#filters').insertAdjacentHTML('beforeend', `<button class="pill catalog-collection-pill" type="button" data-filter="${key}" aria-pressed="false"><span aria-hidden="true">✦</span> ${escapeHtml(label)}</button>`);
}
$('#filters').addEventListener('click', e => {
  const button = e.target.closest('[data-filter]');
  if (!button || (button.dataset.filter === 'forYou' && !recommendedPids.length)) return;
  activeFilter = button.dataset.filter;
  renderCatalog();
});
$('#seasonOptions').addEventListener('change', e => {
  const input = e.target.closest('input[type="checkbox"]');
  if (!input) return;
  input.checked ? activeSeasons.add(input.value) : activeSeasons.delete(input.value);
  renderCatalog();
});
$('#accordSearch').addEventListener('input', renderAccordOptions);
$('#accordOptions').addEventListener('change', e => {
  const input = e.target.closest('input[type="checkbox"]');
  if (!input) return;
  input.checked ? activeAccords.add(input.value) : activeAccords.delete(input.value);
  renderCatalog();
});
$('#activeFilterTags').addEventListener('click', e => {
  const button = e.target.closest('[data-clear-group]');
  if (!button) return;
  if (button.dataset.clearGroup === 'query') { query = ''; $('#searchInput').value = ''; }
  if (button.dataset.clearGroup === 'pill') activeFilter = 'all';
  if (button.dataset.clearGroup === 'season') activeSeasons.delete(button.dataset.clearKey);
  if (button.dataset.clearGroup === 'accord') activeAccords.delete(button.dataset.clearKey);
  renderCatalog();
});
$('#resetFilters').addEventListener('click', resetCatalogFilters);
$('#clearAllFilters').addEventListener('click', resetCatalogFilters);
document.addEventListener('click', e => {
  if (!$('#accordFilter').contains(e.target)) $('#accordFilter').open = false;
  if (!$('#seasonFilter').contains(e.target)) $('#seasonFilter').open = false;
});
$$('#accordFilter, #seasonFilter').forEach(filter => filter.addEventListener('keydown', e => {
  if (e.key === 'Escape') {
    filter.open = false;
    $('summary', filter).focus();
  }
}));
$('#headerCount').addEventListener('click', () => {
  if (window.matchMedia('(max-width: 940px)').matches) openDrawer();
  else $('#selectionPanel').scrollIntoView({behavior:'smooth',block:'center'});
});
$('#openDrawer').addEventListener('click', openDrawer);
$('#closeDrawer').addEventListener('click', closeDrawer);
$('#drawerBackdrop').addEventListener('click', closeDrawer);
$('#finalizeButton').addEventListener('click', openModal);
$('#mobileFinalize').addEventListener('click', openModal);
$('#closeModal').addEventListener('click', closeModal);
$('#modalDone').addEventListener('click', () => selectionState === 'submitted' ? closeModal() : submitSelection());
$('#modalBack').addEventListener('click', closeModal);
$('#modalBackdrop').addEventListener('click', closeModal);
document.addEventListener('keydown', event => {
  if (event.key !== 'Escape') return;
  if ($('#perfumeDialog').open) return;
  if ($('#demoModal').getAttribute('aria-hidden') === 'false') closeModal();
  else if ($('#mobileDrawer').getAttribute('aria-hidden') === 'false') closeDrawer();
});

$('#catalogStatus').addEventListener('click', event => {
  if (event.target.closest('#retryCatalog')) loadCatalog();
});
$('#catalogMore').addEventListener('click', () => { visibleCount += PAGE_SIZE; appendProducts(); });
if ('IntersectionObserver' in window) {
  new IntersectionObserver(entries => {
    if (catalogState === 'ready' && entries.some(entry => entry.isIntersecting) && visibleCount < filteredProducts.length) {
      visibleCount += PAGE_SIZE;
      appendProducts();
    }
  }, {rootMargin: '320px'}).observe($('#catalogMore'));
}
document.addEventListener('error', event => {
  const img = event.target;
  if (!img.matches?.('[data-product-image]')) return;
  if (img.dataset.fallback) { img.hidden = true; return; }
  img.dataset.fallback = 'true';
  img.src = PLACEHOLDER;
  img.alt = 'تصویر عطر موجود نیست';
}, true);
$('#orderState').addEventListener('click', event => {
  if (event.target.closest('#retrySelectionContext')) loadSelectionContext();
});
$('#demoModal').addEventListener('keydown', event => {
  if (event.key !== 'Tab') return;
  const controls = $$('button:not(:disabled):not([hidden])', $('#demoModal'));
  if (!controls.length) { event.preventDefault(); return; }
  const first = controls[0], last = controls.at(-1);
  if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
  else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
});

async function selectionApi(action, extra = {}) {
  const started = performance.now();
  const data = await apiJson(`/api/tester/selection/${action}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token: selectionToken, ...extra }),
  });
  data.requestDurationMs = performance.now() - started;
  return data;
}


function positionForYouHint() {
  const hint = $('#forYouHint');
  if (hint.hidden) return;
  hint.style.setProperty('--hint-shift', '0px');
  const bounds = hint.getBoundingClientRect();
  const shift = Math.max(16 - bounds.left, Math.min(0, document.documentElement.clientWidth - 16 - bounds.right));
  hint.style.setProperty('--hint-shift', `${shift}px`);
  const button = $('#forYouFilter').getBoundingClientRect();
  const arrow = Math.max(16, Math.min(bounds.width - 26, button.left + button.width / 2 - bounds.left - shift - 5));
  hint.style.setProperty('--hint-arrow', `${arrow}px`);
}

function closeForYouHint() {
  clearTimeout(forYouHintTimer);
  if (document.activeElement === $('#closeForYouHint')) $('#forYouFilter').focus({ preventScroll: true });
  $('#forYouHint').hidden = true;
  $('#forYouFilter').removeAttribute('aria-describedby');
}

$('#closeForYouHint').addEventListener('click', closeForYouHint);
$('#forYouHint').addEventListener('keydown', event => {
  if (event.key === 'Escape') { event.stopPropagation(); closeForYouHint(); }
});
window.addEventListener('resize', positionForYouHint);

async function loadPersonalRecommendations() {
  if (recommendationRequestMade || !isSelectionPage || selectionState !== 'pending') return;
  recommendationRequestMade = true;
  try {
    const result = await selectionApi('recommendations');
    if (!Array.isArray(result.pids) || result.pids.length > 20
        || !result.pids.every(pid => typeof pid === 'string' && pid.length > 0 && pid.length <= 128)) return;
    const ids = [...new Set(result.pids)].filter(pid => productsByPid.has(pid) && !fixedHas(pid));
    if (selectionState !== 'pending' || !ids.length) return;
    recommendedPids = ids;
    recommendedPidSet = new Set(ids);
    $('#forYouFilter').hidden = false;
    $('#forYouHintAnchor').hidden = false;
    $('#forYouHint').hidden = false;
    $('#forYouFilter').setAttribute('aria-describedby', 'forYouHintText');
    positionForYouHint();
    forYouHintTimer = setTimeout(closeForYouHint, 30000);
    renderCatalog();
  } catch {
    // A matcher failure never blocks the normal catalog or selection flow.
  }
}

function closeSelectionOverlays() {
  closeForYouHint();
  if ($('#perfumeDialog').open) $('#perfumeDialog').close();
  if ($('#mobileDrawer').classList.contains('is-open')) closeDrawer();
  $('#demoModal').inert = true;
  $('#demoModal').setAttribute('aria-hidden', 'true');
  $('#modalBackdrop').hidden = true;
  document.body.style.overflow = '';
}

function checkSelectionDeadline() {
  clearTimeout(selectionExpiryTimer);
  // Let the submit request and its recovery finish before expiring the page.
  if (!isSelectionPage || submitBusy || !['pending', 'submitting', 'uncertain'].includes(selectionState)) return;
  const remaining = selectionDeadline - performance.now();
  if (remaining > 0) {
    selectionExpiryTimer = setTimeout(checkSelectionDeadline, Math.min(remaining, 30000));
    return;
  }
  selectionState = 'expired';
  closeSelectionOverlays();
  updateSelectionPage();
  $('#selectionNoticeTitle').focus({preventScroll:true});
}

function renderSelectionCountdown() {
  const seconds = Math.max(0, Math.ceil((selectionDeadline - performance.now()) / 1000));
  const minutes = countdownNumber.format(Math.floor(seconds / 60));
  const remainder = countdownNumber.format(seconds % 60);
  for (const countdown of selectionCountdowns) {
    $('[role="timer"]', countdown).textContent = `${minutes}:${remainder}`;
    countdown.dataset.urgency = seconds <= 60 ? 'critical' : seconds <= 300 ? 'warning' : 'normal';
  }
  if (seconds === 0) checkSelectionDeadline();
}

function updateSelectionCountdown() {
  const active = isSelectionPage && selectionState === 'pending' && !submitBusy;
  for (const countdown of selectionCountdowns) countdown.hidden = !active;
  if (!active) {
    clearInterval(selectionCountdownInterval);
    selectionCountdownInterval = undefined;
    return;
  }
  selectionCountdownInterval ??= setInterval(renderSelectionCountdown, 1000);
  renderSelectionCountdown();
}

function renderSelectionNotice() {
  const expired = selectionState === 'expired';
  const waiting = selectionState === 'awaiting_sms';
  $('#selectionNotice').hidden = !['expired', 'awaiting_sms', 'review_required'].includes(selectionState);
  $('#selectionNoticeTitle').textContent = expired ? 'مهلت انتخاب تسترهای شما به پایان رسیده است.'
    : waiting ? 'در انتظار تأیید ارسال پیامک' : 'وضعیت انتخاب‌های شما نیاز به بررسی دارد.';
  $('#selectionNoticeDescription').textContent = expired
    ? 'مشتری عزیز، مهلت انتخاب عطرهای پک تستر شما به پایان رسیده است.'
    : waiting ? 'تأیید موفق ارسال پیامک هنوز ثبت نشده است. لطفاً کمی بعد وضعیت را دوباره بررسی کنید.'
    : 'ثبت انتخاب‌های شما نیمه‌تمام است. لطفاً برای بررسی وضعیت با پشتیبانی تماس بگیرید.';
  $('#selectionNoticeDefault').hidden = !expired;
  $('#selectionNoticeDefault').textContent = 'پک تستر پیش‌فرض متناسب با جنسیتی که هنگام ثبت سفارش انتخاب کرده‌اید، برای شما ارسال خواهد شد.';
  $('#refreshSelectionNotice').hidden = !waiting;
}

function updateSelectionPage() {
  const browsing = ['pending', 'submitting', 'uncertain', 'preview'].includes(selectionState);
  $('#collection').hidden = !browsing;
  $('#mobileSelectionBar').hidden = !browsing;
  $('#submittedSelection').hidden = selectionState !== 'submitted';
  renderSelectionNotice();
  $('.order-card').setAttribute('aria-busy', String(selectionState === 'loading'));
  $('#orderFields').hidden = ['loading', 'error', 'preview'].includes(selectionState);
  $('#orderState').hidden = ['pending', 'submitted', 'submitting', 'expired', 'awaiting_sms', 'review_required'].includes(selectionState);
  $('#headerCount').disabled = !browsing;
  renderSelection();
  renderCatalog(false);
  updateSelectionCountdown();
  if (isQuestionnaireSelection) document.dispatchEvent(new Event('tester:selection-state'));
}

function setCatalogExclusions(pids) {
  const exclusions = new Set(pids);
  if (exclusions.size === excludedCatalogPids.size && [...exclusions].every(fixedHas)) return;
  excludedCatalogPids = exclusions;
  if (catalogState === 'ready') refreshAccordOptions();
}

function renderSubmittedList(names) {
  submittedNames = names;
  $('#submittedList').innerHTML = names.map(name => `<li>${escapeHtml(name)}</li>`).join('');
}

function restoreFlowSelections(selection, total) {
  const {customer_count: capacity, matcher_count: matcherCount, status, flow_stage: stage} = selection;
  if (selection.flow_version !== 2 || !Number.isSafeInteger(capacity) || capacity < 1
      || !Number.isSafeInteger(matcherCount) || matcherCount < 0 || matcherCount + capacity !== total
      || !['not_started', 'questionnaire', 'matching', 'customer_selection', 'confirmation', 'completed'].includes(stage)
      || !Number.isSafeInteger(selection.flow_revision)) throw new Error('Invalid questionnaire flow');
  if (selection.availability === 'active' && ['questionnaire', 'matching'].includes(stage)
      && (!Array.isArray(selection.questions) || !selection.questions.length)) throw new Error('Missing questionnaire');
  questionnaireSelection = selection;
  MAX_TESTERS = capacity;
  setCatalogExclusions([...(selection.matcher?.selected_pids || []),
    ...(selection.matcher?.excluded_alias_pids || []), ...(selection.purchased_excluded_pids || [])]);
  if (status === 'submitted') {
    fixedPids = [];
    return;
  }
  const customerPids = selection.customer?.selected_pids || [];
  fixedPids = selection.matcher?.selected_pids || [];
  selected.splice(0, selected.length, ...customerPids);
  for (const part of [selection.matcher, selection.customer]) {
    part?.selected_pids?.forEach((pid, i) => {
      if (!getProduct(pid)) {
        productsByPid.set(pid, {pid, name: part.selected_names?.[i] || pid});
        if (catalogState === 'ready') unavailablePids.add(pid);
      }
    });
  }
}

function applySelectionContext(data) {
  if (!data.order || !['pending', 'submitted', 'submitting', 'review_required'].includes(data.selection?.status)
      || !Number.isSafeInteger(data.order.tester_count) || data.order.tester_count < 1 || typeof data.order.customer_name !== 'string'
      || typeof data.order.phone !== 'string' || typeof data.order.id !== 'string') throw new Error('Invalid context');
  const status = data.selection.status;
  if (status === 'submitted' && (!Array.isArray(data.selection.selected_names) || !data.selection.selected_names.length
      || !data.selection.selected_names.every(name => typeof name === 'string' && name.trim())
      || !Array.isArray(data.selection.selected_pids)
      || data.selection.selected_pids.length !== data.selection.selected_names.length
      || !data.selection.selected_pids.every(pid => typeof pid === 'string' && pid.trim() && pid === pid.trim()
        && pid.length <= 128 && !/[\x00-\x1f]/.test(pid))
      || new Set(data.selection.selected_pids).size !== data.selection.selected_pids.length
      || data.order.tester_count !== data.selection.selected_pids.length)) throw new Error('Invalid receipt');
  let receiptPids;
  let receiptNamesByPid;
  if (status === 'submitted') {
    const {selected_pids: pids, selected_names: names, customer_count, selection_breakdown} = data.selection;
    receiptNamesByPid = new Map(pids.map((pid, i) => [pid, names[i]]));
    receiptPids = isQuestionnaireSelection ? selection_breakdown?.customer_pids : pids;
    if (isQuestionnaireSelection && (!Array.isArray(receiptPids) || receiptPids.length !== customer_count
        || new Set(receiptPids).size !== receiptPids.length || !receiptPids.every(pid => receiptNamesByPid.has(pid)))) {
      throw new Error('Invalid customer receipt');
    }
  }
  if (status === 'pending' && data.order.tester_count > 498) throw new Error('Invalid capacity');
  $('#orderCustomerName').textContent = data.order.customer_name;
  $('#orderNumber').textContent = data.order.id;
  $('#orderPhone').textContent = data.order.phone;
  const availability = data.selection.availability;
  if (!['active', 'expired', 'awaiting_sms', 'review_required', 'submitted'].includes(availability)) throw new Error('Invalid window');
  if (availability === 'active' && (!Number.isFinite(data.selection.remaining_seconds) || data.selection.remaining_seconds <= 0)) throw new Error('Invalid window');
  if (isQuestionnaireSelection) restoreFlowSelections(data.selection, data.order.tester_count);
  else if (status !== 'submitted') {
    MAX_TESTERS = data.order.tester_count;
    const blocked = data.selection.purchased_excluded_pids || [];
    // Older servers only send the combined exclusion list.
    const hard = new Set(data.selection.mandatory_excluded_pids || blocked);
    if (availability === 'active') selected.splice(0, selected.length, ...selected.filter(pid => !hard.has(pid)));
    setCatalogExclusions(blocked.filter(pid => hard.has(pid) || !selectedHas(pid)));
  }
  const displayCount = isQuestionnaireSelection ? MAX_TESTERS : data.order.tester_count;
  $$('[data-tester-count]').forEach(node => { node.textContent = farsiNumber(displayCount); });
  selectionDeadline = performance.now() + Math.max(0, (data.selection.remaining_seconds || 0) * 1000 - (data.requestDurationMs || 0));
  selectionState = status === 'submitted' ? 'submitted' : availability === 'active' ? 'pending' : availability;
  $('#selectionNoticeSupport').hidden = !data.selection.requires_support;
  submissionPids = null;
  if (status === 'submitted') {
    // The receipt uses immutable saved names, independent of later catalog stock.
    renderSubmittedList(receiptPids.map(pid => receiptNamesByPid.get(pid)));
    selected.splice(0, selected.length, ...receiptPids);
    receiptPids.forEach((pid, i) => productsByPid.set(pid, {pid, name: submittedNames[i]}));
  }
  if (['expired', 'awaiting_sms', 'review_required'].includes(selectionState)) closeSelectionOverlays();
  updateSelectionPage();
  checkSelectionDeadline();
}

function setContextError(error, recovering = false) {
  selectionState = recovering ? 'uncertain' : 'error';
  const message = error.message === 'API request failed' || !error.status
    ? 'ارتباط با سرویس برقرار نشد. لطفاً دوباره وضعیت سفارش را بررسی کنید.' : error.message;
  $('#orderState').innerHTML = `<strong>${recovering ? 'وضعیت ثبت هنوز مشخص نیست' : 'دریافت سفارش ممکن نشد'}</strong><p>${escapeHtml(message)}</p>
    <button type="button" id="retrySelectionContext">بررسی دوباره</button>`;
  updateSelectionPage();
}

async function recoverFlowContext() {
  try {
    applySelectionContext(await selectionApi('context'));
  } catch (error) {
    setContextError(error);
  }
}

async function loadSelectionContext() {
  if (contextBusy || submitBusy || flowBusy) return;
  contextBusy = true;
  const recovering = selectionState === 'uncertain';
  if (!recovering && (!isQuestionnaireSelection || selectionState !== 'pending')) selectionState = 'loading';
  $('#orderState').textContent = 'در حال بررسی وضعیت سفارش…';
  updateSelectionPage();
  try {
    const data = await selectionApi('context');
    applySelectionContext(data);
    if (!isQuestionnaireSelection && selectionState === 'pending' && catalogState !== 'ready') await loadCatalog();
    if (!isQuestionnaireSelection && selectionState === 'pending' && catalogState === 'ready') void loadPersonalRecommendations();
  } catch (error) {
    setContextError(error, recovering);
  } finally {
    contextBusy = false;
    if (isQuestionnaireSelection) updateSelectionPage();
  }
}

function setSubmissionFeedback(message) {
  const feedback = $(isQuestionnaireSelection ? '#packReviewStatus' : '#submissionMessage');
  feedback.textContent = message;
  feedback.hidden = !message;
}

function showSubmissionSuccess() {
  $('#modalTitle').textContent = 'انتخاب‌های شما با موفقیت ثبت شد.';
  $('#modalDescription').textContent = `${farsiNumber(submittedNames.length)} عطر انتخابی شما برای آماده‌سازی پک تستر ثبت شدند. از همراهی شما با سراد سپاسگزاریم.`;
  $('#modalSelected').innerHTML = submittedNames.map(name => `<li>${escapeHtml(name)}</li>`).join('');
  $('#modalDone').textContent = 'مشاهده انتخاب‌های ثبت‌شده';
  $('#modalBack').hidden = true;
  setSubmissionFeedback('');
}

async function submitSelection() {
  if (submitBusy || !isSelectionPage || !['pending', 'uncertain'].includes(selectionState) || selected.length !== MAX_TESTERS) return;
  if (isQuestionnaireSelection && (flowBusy || contextBusy || questionnaireSelection?.flow_stage !== 'confirmation')) return;
  if (deadlinePassed()) { checkSelectionDeadline(); await loadSelectionContext(); return; }
  submissionPids = submissionPids || [...selected];
  submitBusy = true;
  selectionState = 'submitting';
  $('#modalDone').disabled = true;
  $('#modalDone').textContent = 'در حال ثبت انتخاب‌ها…';
  $('#closeModal').disabled = true;
  $('#modalBack').disabled = true;
  setSubmissionFeedback('');
  updateSelectionPage();
  try {
    const result = await selectionApi('submit', { pids: submissionPids });
    if (result.selection?.status !== 'submitted') throw new Error('Unknown submission result');
    applySelectionContext(result);
    showSubmissionSuccess();
  } catch (error) {
    // A lost response is never interpreted as success. Ask the server to resume
    // its saved intent or report pending, then allow changes only when confirmed.
    try {
      const result = await selectionApi('context');
      applySelectionContext(result);
      if (selectionState === 'submitted') showSubmissionSuccess();
      else if (selectionState === 'pending') {
        setSubmissionFeedback(error.status ? error.message : 'ثبت انجام نشده است. اتصال را بررسی کنید و دوباره تلاش کنید.');
        $('#modalDone').textContent = 'تلاش دوباره برای ثبت';
        if (error.code === 'products_unavailable') {
          // Keep existing picks visible so unavailable products can be removed.
          await loadCatalog();
        }
      }
    } catch {
      selectionState = error.code === 'selection_expired' || deadlinePassed() ? 'expired' : 'uncertain';
      setSubmissionFeedback('نتیجهٔ ثبت مشخص نیست. انتخاب‌ها تا بررسی وضعیت قفل هستند؛ دوباره تلاش کنید.');
      $('#modalDone').textContent = 'بررسی وضعیت و تلاش دوباره';
      $('#orderState').innerHTML = '<strong>در انتظار تأیید وضعیت ثبت</strong><p>انتخاب‌ها تا بررسی نتیجه قابل تغییر نیستند.</p><button type="button" id="retrySelectionContext">بررسی وضعیت ثبت</button>';
    }
  } finally {
    submitBusy = false;
    $('#modalDone').disabled = false;
    $('#closeModal').disabled = false;
    $('#modalBack').disabled = false;
    updateSelectionPage();
    checkSelectionDeadline();
    if (selectionState === 'expired') closeSelectionOverlays();
  }
}

$('#refreshSelectionNotice').addEventListener('click', loadSelectionContext);
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && isSelectionPage && selectionState !== 'submitted') {
    checkSelectionDeadline();
    loadSelectionContext();
  }
});

renderSelection();
if (isSelectionPage) loadSelectionContext();
else {
  $('#orderState').innerHTML = `<strong>پیش‌نمایش کاتالوگ سراد</strong><p>برای مشاهده سفارش و ثبت ${farsiNumber(MAX_TESTERS)} تستر، لینک اختصاصی پیامک را باز کنید.</p>`;
  updateSelectionPage();
  loadCatalog();
}
