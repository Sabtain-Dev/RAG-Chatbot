/**
 * LumeLuxe AI Assistant — Stage 2 standalone frontend.
 *
 * Preserved contract (unchanged backend):
 *   GET  /health
 *   POST /chat/stream  { message, session_id } -> SSE: meta | token | done | error
 *   POST /chat/reset   { session_id }
 *
 * No mock replies and no fixture products: every answer, price and availability
 * value shown in the UI comes from the API response. Product cards render only
 * when the response carries real product data (see
 * doc-agent/Lumeluxe-Audit/09-STAGE-2-IMPLEMENTATION-REPORT.md §6).
 */
const CONFIG = {
  API_URL: (function () {
    const override = window.LUMELUXE_CHAT_API_URL;
    if (typeof override === 'string' && override.trim()) return override.trim().replace(/\/+$/, '');
    const host = window.location.hostname;
    if (host === 'localhost' || host === '127.0.0.1' || host === '') return 'http://localhost:8000';
    return 'https://lumeluxe-chatbot-6fe84.containers.snapdeploy.app';
  })(),
  SESSION_KEY: 'lumeluxe_chat_session_id',
  MAX_MESSAGE: 500,
  HEALTH_TIMEOUT_MS: 8000,
  REQUEST_TIMEOUT_MS: 60000,
  IDLE_TIMEOUT_MS: 20000,
  RATE_COOLDOWN_S: 15,
  MAX_PRODUCT_CARDS: 3,
};

const COPY = {
  connecting: 'Connecting',
  ready: 'Online',
  waking: 'Waking up',
  offline: 'Offline',
  error: 'Offline',
  stripConnecting: 'Connecting to the assistant…',
  stripWaking: 'The assistant is waking up. This can take up to a minute.',
  stripError: 'Something went wrong. Please try again.',
  stripOffline: 'You appear to be offline. Check your connection.',
  stripRate: 'You are sending messages a little too quickly. Please wait a moment.',
  thinking: 'Checking the store information…',
  stopped: 'Response stopped.',
  empty: 'I could not find that in the store information. Our team can help on WhatsApp.',
  genericError: 'Something went wrong. Please try again.',
  wakingError: 'The assistant is still waking up. Please try again in a moment.',
  tooLong: 'Please keep your message under ' + 500 + ' characters.',
};

// ---------- State ----------
const state = {
  status: 'connecting', // connecting | ready | waking | offline | error | thinking | streaming | rate_limited
  open: false,
  messages: [],
  sessionId: null,
  busy: false,
  streaming: false,
  abort: null,
  healthTimer: null,
  healthAttempts: 0,
  cooldownTimer: null,
  lastUserText: '',
  confirmReset: false,
  followScroll: true,
};

// ---------- DOM ----------
const $ = (id) => document.getElementById(id);
const root = $('ll-chat-root');
const launcher = $('ll-chat-launcher');
const panel = $('ll-chat-panel');
const closeBtn = $('ll-chat-close');
const resetBtn = $('ll-chat-reset');
const retryBtn = $('ll-chat-retry');
const statusDot = $('ll-chat-status-dot');
const statusText = $('ll-chat-status-text');
const statusStrip = $('ll-chat-status-strip');
const statusStripText = $('ll-chat-status-strip-text');
const statusStripDot = statusStrip ? statusStrip.querySelector('.ll-chat-status-strip__dot') : null;
const messagesEl = $('ll-chat-messages');
const welcomeEl = $('ll-chat-welcome');
const newBtn = $('ll-chat-new');
const form = $('ll-chat-form');
const input = $('ll-chat-input');
const sendBtn = $('ll-chat-send');
const counter = $('ll-chat-counter');
const srStatus = $('ll-chat-sr-status');
const confirmBox = $('ll-chat-reset-confirm');
const confirmYes = $('ll-chat-confirm-yes');
const confirmCancel = $('ll-chat-confirm-cancel');

const LOGO_SRC = 'lumeluxe-chatbot-logo.jpeg';

// ---------- Utilities ----------
function uid() { return Math.random().toString(36).slice(2, 10); }
function escapeHtml(str) {
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}
function sanitizeUrl(url) {
  const raw = String(url || '').trim();
  if (!raw) return null;
  try {
    const u = new URL(raw, window.location.origin);
    if (u.protocol === 'https:' || u.protocol === 'http:') return u.href;
  } catch {}
  return null;
}
function announce(text) {
  if (!srStatus) return;
  srStatus.textContent = '';
  setTimeout(() => { srStatus.textContent = text; }, 60);
}
function isOnline() { return navigator.onLine !== false; }
function isMobileSheet() { return window.matchMedia('(max-width: 639px)').matches; }

function saveSession(id) { try { localStorage.setItem(CONFIG.SESSION_KEY, id); } catch {} }
function loadSession() { try { return localStorage.getItem(CONFIG.SESSION_KEY); } catch { return null; } }
function newSessionId() {
  return (window.crypto && window.crypto.randomUUID)
    ? window.crypto.randomUUID()
    : ('ll-' + Date.now() + '-' + Math.random().toString(16).slice(2));
}
function getOrCreateSession() {
  if (state.sessionId) return state.sessionId;
  const existing = loadSession();
  state.sessionId = existing || newSessionId();
  saveSession(state.sessionId);
  return state.sessionId;
}

// ---------- Safe Markdown ----------
function renderInline(text) {
  let s = escapeHtml(text);
  s = s.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/`([^`]+?)`/g, '<code>$1</code>');
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, (m, label, url) => {
    const safe = sanitizeUrl(url);
    if (!safe) return label;
    return '<a href="' + escapeHtml(safe) + '" target="_blank" rel="noopener noreferrer">' + label + '</a>';
  });
  s = s.replace(/(^|[\s(])(https?:\/\/[^\s<)]+)/g, (m, pre, url) => {
    const safe = sanitizeUrl(url);
    if (!safe) return m;
    return pre + '<a href="' + escapeHtml(safe) + '" target="_blank" rel="noopener noreferrer">' + escapeHtml(url) + '</a>';
  });
  return s;
}

function isTableDivider(line) { return /^\s*\|?[\s:-]+\|[\s:|-]+\|?\s*$/.test(line); }

function renderTable(lines) {
  const parse = (line) => line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => c.trim());
  const headers = parse(lines[0]);
  const rows = lines.slice(2).map(parse);
  const thead = '<thead><tr>' + headers.map((h) => '<th>' + renderInline(h) + '</th>').join('') + '</tr></thead>';
  const tbody = '<tbody>' + rows.map((r) => '<tr>' + r.map((c) => '<td>' + renderInline(c) + '</td>').join('') + '</tr>').join('') + '</tbody>';
  return '<div class="ll-msg__table-wrap"><table class="ll-msg__table">' + thead + tbody + '</table></div>';
}

function renderMarkdown(text) {
  const lines = String(text || '').replace(/\r\n/g, '\n').split('\n');
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }

    if (line.includes('|') && i + 1 < lines.length && isTableDivider(lines[i + 1])) {
      const tableLines = [];
      while (i < lines.length && lines[i].includes('|') && lines[i].trim()) { tableLines.push(lines[i]); i++; }
      out.push(renderTable(tableLines));
      continue;
    }
    if (/^\s*[-*]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) { items.push(lines[i].replace(/^\s*[-*]\s+/, '')); i++; }
      out.push('<ul>' + items.map((it) => '<li>' + renderInline(it) + '</li>').join('') + '</ul>');
      continue;
    }
    if (/^\s*\d+\.\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) { items.push(lines[i].replace(/^\s*\d+\.\s+/, '')); i++; }
      out.push('<ol>' + items.map((it) => '<li>' + renderInline(it) + '</li>').join('') + '</ol>');
      continue;
    }
    const para = [];
    while (
      i < lines.length && lines[i].trim() &&
      !/^\s*[-*]\s+/.test(lines[i]) && !/^\s*\d+\.\s+/.test(lines[i]) &&
      !(lines[i].includes('|') && i + 1 < lines.length && isTableDivider(lines[i + 1]))
    ) { para.push(lines[i]); i++; }
    out.push('<p>' + para.map(renderInline).join('<br>') + '</p>');
  }
  return out.join('');
}

// ---------- Scrolling ----------
function distanceFromBottom() {
  return messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight;
}
function showNewPill(show) {
  if (!newBtn) return;
  newBtn.hidden = !show;
  newBtn.classList.toggle('is-visible', show);
}
function scrollToBottom(force) {
  if (!messagesEl) return;
  if (force || distanceFromBottom() < 80) {
    messagesEl.scrollTop = messagesEl.scrollHeight;
    state.followScroll = true;
    showNewPill(false);
  }
}

// ---------- Message rendering ----------
function insertMessageNode(node) {
  if (newBtn && newBtn.parentNode === messagesEl) messagesEl.insertBefore(node, newBtn);
  else messagesEl.appendChild(node);
}
function showWelcome(show) { if (welcomeEl) welcomeEl.hidden = !show; }
function hasConversation() { return state.messages.some((m) => m.role === 'user' || m.role === 'assistant'); }

function makePlaceholderTile() {
  const tile = document.createElement('div');
  tile.className = 'll-product-card__placeholder';
  tile.setAttribute('aria-hidden', 'true');
  tile.innerHTML = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none"><path d="M4 8h3l1.5-2h7L17 8h3v11H4V8z" stroke="currentColor" stroke-width="1.5"/><circle cx="12" cy="13" r="3" stroke="currentColor" stroke-width="1.5"/></svg>';
  return tile;
}

/**
 * Product card. Renders only real fields supplied by the API response.
 * Missing values are omitted, never invented. A card without a safe product
 * URL is rendered as a static block instead of a dead link.
 */
function buildProductCard(product) {
  if (!product || typeof product !== 'object' || !product.name) return null;
  const url = sanitizeUrl(product.url);
  const card = document.createElement(url ? 'a' : 'div');
  card.className = 'll-product-card';
  if (url) {
    card.href = url;
    card.target = '_blank';
    card.rel = 'noopener noreferrer';
    card.setAttribute('aria-label', product.name + ' — view product');
  }

  const media = document.createElement('div');
  media.className = 'll-product-card__media';
  const imageUrl = sanitizeUrl(product.image);
  if (imageUrl) {
    const img = document.createElement('img');
    img.src = imageUrl;
    img.alt = product.name;
    img.loading = 'lazy';
    img.decoding = 'async';
    img.addEventListener('error', () => { img.replaceWith(makePlaceholderTile()); }, { once: true });
    media.appendChild(img);
  } else {
    media.appendChild(makePlaceholderTile());
  }

  const body = document.createElement('div');
  body.className = 'll-product-card__body';

  const name = document.createElement('p');
  name.className = 'll-product-card__name';
  name.textContent = product.name;
  body.appendChild(name);

  if (product.description) {
    const desc = document.createElement('p');
    desc.className = 'll-product-card__meta';
    desc.textContent = String(product.description);
    body.appendChild(desc);
  }

  const row = document.createElement('div');
  row.className = 'll-product-card__row';
  if (product.price !== undefined && product.price !== null && product.price !== '') {
    const price = document.createElement('span');
    price.className = 'll-product-card__price';
    const currency = typeof product.currency === 'string' ? product.currency + ' ' : '';
    price.textContent = typeof product.price === 'number'
      ? currency + product.price.toLocaleString()
      : String(product.price);
    row.appendChild(price);
  }
  if (product.originalPrice && product.originalPrice !== product.price) {
    const old = document.createElement('span');
    old.className = 'll-product-card__price-old';
    const currency = typeof product.currency === 'string' ? product.currency + ' ' : '';
    old.textContent = typeof product.originalPrice === 'number'
      ? currency + product.originalPrice.toLocaleString()
      : String(product.originalPrice);
    row.appendChild(old);
  }
  if (product.availability) {
    const stock = document.createElement('span');
    const stateClass = product.availabilityState === 'out' ? 'is-out' : product.availabilityState === 'low' ? 'is-low' : 'is-in';
    stock.className = 'll-product-card__stock ' + stateClass;
    stock.textContent = String(product.availability);
    row.appendChild(stock);
  }
  if (row.childElementCount) body.appendChild(row);

  if (url) {
    const cta = document.createElement('span');
    cta.className = 'll-product-card__cta';
    cta.innerHTML = 'View product <svg width="12" height="12" viewBox="0 0 24 24" fill="none" aria-hidden="true" focusable="false"><path d="M7 17L17 7M8 7h9v9" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>';
    body.appendChild(cta);
  }

  card.append(media, body);
  return card;
}

function appendMessage(msg, { scroll = true } = {}) {
  state.messages.push(msg);
  const row = document.createElement('div');
  row.className = 'll-msg ll-msg--' + (msg.role === 'user' ? 'user' : msg.role === 'system' ? 'system' : 'bot');
  row.dataset.id = msg.id;

  if (msg.role === 'assistant') {
    const avatar = document.createElement('div');
    avatar.className = 'll-msg__avatar';
    avatar.setAttribute('aria-hidden', 'true');
    const img = document.createElement('img');
    img.src = LOGO_SRC;
    img.alt = '';
    img.width = 24;
    img.height = 24;
    avatar.appendChild(img);
    row.appendChild(avatar);
  }

  const bubble = document.createElement('div');
  bubble.className = 'll-msg__bubble';

  let content = null;
  if (msg.role === 'user' || msg.role === 'system') {
    const p = document.createElement('p');
    p.textContent = msg.text || '';
    if (msg.role === 'system') bubble.textContent = msg.text || '';
    else bubble.appendChild(p);
  } else {
    content = document.createElement('div');
    content.className = 'll-msg__content';
    content.innerHTML = renderMarkdown(msg.text || '');
    bubble.appendChild(content);
    const products = Array.isArray(msg.products) ? msg.products : [];
    products.slice(0, CONFIG.MAX_PRODUCT_CARDS).forEach((p) => {
      const card = buildProductCard(p);
      if (card) bubble.appendChild(card);
    });
  }

  row.appendChild(bubble);
  insertMessageNode(row);
  showWelcome(false);
  if (scroll) scrollToBottom(state.followScroll ? false : true);
  return { row, bubble, content };
}

function appendTyping() {
  const row = document.createElement('div');
  row.className = 'll-msg ll-msg--bot';
  row.id = 'll-typing-row';
  const avatar = document.createElement('div');
  avatar.className = 'll-msg__avatar';
  avatar.setAttribute('aria-hidden', 'true');
  const img = document.createElement('img');
  img.src = LOGO_SRC;
  img.alt = '';
  img.width = 24;
  img.height = 24;
  avatar.appendChild(img);
  const bubble = document.createElement('div');
  bubble.className = 'll-msg__bubble';
  bubble.innerHTML = '<div class="ll-typing" aria-label="Assistant is checking the store information"><span class="ll-typing__dot"></span><span class="ll-typing__dot"></span><span class="ll-typing__dot"></span><span class="ll-typing-label">' + escapeHtml(COPY.thinking) + '</span></div>';
  row.append(avatar, bubble);
  insertMessageNode(row);
  scrollToBottom(true);
  return row;
}
function removeTyping() {
  const el = document.getElementById('ll-typing-row');
  if (el) el.remove();
}

function appendNotice(text, { retry = false, onRetry = null } = {}) {
  const wrap = document.createElement('div');
  wrap.className = 'll-notice';
  const p = document.createElement('p');
  p.textContent = text;
  wrap.appendChild(p);
  if (retry && onRetry) {
    const actions = document.createElement('div');
    actions.className = 'll-notice__actions';
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'll-notice__btn';
    btn.textContent = 'Retry';
    btn.addEventListener('click', onRetry);
    actions.appendChild(btn);
    wrap.appendChild(actions);
  }
  insertMessageNode(wrap);
  scrollToBottom(true);
  return wrap;
}

// ---------- Status / composer ----------
function setStatus(next, detail) {
  state.status = next;
  const dotState = (next === 'thinking' || next === 'streaming' || next === 'rate_limited') ? 'ready' : next;
  statusDot.dataset.status = dotState;
  statusText.textContent = {
    connecting: COPY.connecting,
    ready: COPY.ready,
    waking: COPY.waking,
    offline: COPY.offline,
    error: COPY.error,
    thinking: COPY.ready,
    streaming: COPY.ready,
    rate_limited: COPY.ready,
  }[next] || COPY.connecting;

  let stripMsg = '';
  let showRetry = false;
  let stripIsError = false;
  if (next === 'connecting') stripMsg = COPY.stripConnecting;
  else if (next === 'waking') { stripMsg = COPY.stripWaking; showRetry = true; }
  else if (next === 'offline') { stripMsg = COPY.stripOffline; stripIsError = true; }
  else if (next === 'error') { stripMsg = detail || COPY.stripError; showRetry = true; stripIsError = true; }
  else if (next === 'rate_limited') { stripMsg = detail || COPY.stripRate; stripIsError = true; }

  if (stripMsg) {
    statusStrip.hidden = false;
    statusStripText.textContent = stripMsg;
    retryBtn.hidden = !showRetry;
    statusStripDot.classList.toggle('is-error', stripIsError);
  } else {
    statusStrip.hidden = true;
    retryBtn.hidden = true;
  }
  syncComposer();
}

function isBlockingStatus() {
  return state.status === 'connecting' || state.status === 'waking' || state.status === 'offline' || state.status === 'rate_limited';
}

function syncComposer() {
  const canSend = (state.status === 'ready' || state.status === 'error') && !state.busy && !state.streaming;
  input.disabled = isBlockingStatus();
  sendBtn.disabled = state.streaming ? false : (!canSend || !input.value.trim());
  sendBtn.dataset.mode = state.streaming ? 'stop' : 'send';
  sendBtn.setAttribute('aria-label', state.streaming ? 'Stop response' : 'Send message');
  resetBtn.disabled = state.busy || state.streaming;
}

function updateCounter() {
  const len = input.value.length;
  const visible = len >= 450;
  counter.textContent = visible ? (len + '/' + CONFIG.MAX_MESSAGE) : '';
  counter.classList.toggle('is-visible', visible);
  input.parentNode.classList.toggle('has-counter', visible);
}

// ---------- Panel open / close ----------
function syncModality() {
  if (!state.open) return;
  if (isMobileSheet()) {
    panel.setAttribute('aria-modal', 'true');
    document.body.style.overflow = 'hidden';
    // The sheet covers the launcher; remove it from the tab order as well.
    launcher.hidden = true;
  } else {
    panel.setAttribute('aria-modal', 'false');
    document.body.style.overflow = '';
    launcher.hidden = false;
  }
}

function openPanel() {
  state.open = true;
  panel.classList.add('is-open');
  panel.removeAttribute('inert');
  panel.setAttribute('aria-hidden', 'false');
  launcher.setAttribute('aria-expanded', 'true');
  launcher.setAttribute('aria-label', 'Close chat assistant');
  syncModality();
  if (!state.healthTimer && state.status === 'connecting') startHealthCheck();
  const moveFocus = () => {
    if (isMobileSheet()) closeBtn.focus({ preventScroll: true });
    else input.focus({ preventScroll: true });
  };
  requestAnimationFrame(moveFocus);
  setTimeout(moveFocus, 40);
}

function closePanel() {
  state.open = false;
  launcher.hidden = false;
  panel.classList.remove('is-open');
  panel.setAttribute('inert', '');
  panel.setAttribute('aria-hidden', 'true');
  panel.setAttribute('aria-modal', 'false');
  launcher.setAttribute('aria-expanded', 'false');
  launcher.setAttribute('aria-label', 'Open chat assistant');
  document.body.style.overflow = '';
  closeResetConfirm();
  showNewPill(false);
  launcher.focus({ preventScroll: true });
}

function restoreFocus(inPanel) {
  requestAnimationFrame(() => {
    const target = inPanel ? (!isMobileSheet() && !input.disabled ? input : closeBtn) : launcher;
    target.focus({ preventScroll: true });
  });
}

function trapFocus(e) {
  if (!state.open) return;
  if (e.key === 'Escape') {
    if (state.confirmReset) { e.preventDefault(); closeResetConfirm(); restoreFocus(true); return; }
    e.preventDefault();
    closePanel();
    return;
  }
  // Desktop panel is non-modal: no focus trap. Mobile sheet is modal.
  if (e.key !== 'Tab' || !isMobileSheet()) return;
  const items = Array.from(panel.querySelectorAll('button:not([disabled]):not([hidden]), [href], input:not([disabled]), [tabindex]:not([tabindex="-1"])'))
    .filter((el) => el.offsetParent !== null);
  if (!items.length) return;
  const first = items[0];
  const last = items[items.length - 1];
  if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
  else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
}

// ---------- Health ----------
async function fetchWithTimeout(url, options, timeoutMs) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(new Error('timeout')), timeoutMs);
  try {
    return await fetch(url, Object.assign({}, options, { signal: controller.signal }));
  } finally {
    clearTimeout(timer);
  }
}

async function checkHealth() {
  if (!isOnline()) { setStatus('offline'); return false; }
  setStatus('connecting');
  try {
    const res = await fetchWithTimeout(CONFIG.API_URL + '/health', { method: 'GET', cache: 'no-store' }, CONFIG.HEALTH_TIMEOUT_MS);
    if (res.ok) {
      state.healthAttempts = 0;
      clearTimeout(state.healthTimer);
      state.healthTimer = null;
      setStatus('ready');
      return true;
    }
    state.healthAttempts++;
    setStatus('waking');
    scheduleHealthRetry();
    return false;
  } catch (err) {
    state.healthAttempts++;
    if (!isOnline()) { setStatus('offline'); return false; }
    setStatus('waking');
    scheduleHealthRetry();
    return false;
  }
}

function scheduleHealthRetry() {
  clearTimeout(state.healthTimer);
  const delays = [2000, 4000, 8000, 15000, 30000];
  if (state.healthAttempts > delays.length) { state.healthTimer = null; return; }
  const delay = delays[Math.min(state.healthAttempts - 1, delays.length - 1)];
  state.healthTimer = setTimeout(() => checkHealth(), delay);
}

function startHealthCheck() {
  clearTimeout(state.healthTimer);
  state.healthTimer = null;
  state.healthAttempts = 0;
  checkHealth();
}

// ---------- Rate limit cooldown ----------
function startRateCooldown(seconds) {
  clearInterval(state.cooldownTimer);
  let remaining = seconds;
  const tick = () => {
    if (remaining > 0) {
      statusStrip.hidden = false;
      statusStripText.textContent = COPY.stripRate + ' (' + remaining + 's)';
      remaining -= 1;
      return;
    }
    clearInterval(state.cooldownTimer);
    state.cooldownTimer = null;
    if (isOnline()) setStatus('ready');
    else setStatus('offline');
  };
  tick();
  state.cooldownTimer = setInterval(tick, 1000);
}

// ---------- Messaging ----------
async function handleSend(textOverride) {
  const text = (typeof textOverride === 'string' ? textOverride : input.value).trim();
  if (!text || state.busy || state.streaming) return;
  if (isBlockingStatus()) return;
  if (!isOnline()) { setStatus('offline'); return; }
  if (text.length > CONFIG.MAX_MESSAGE) { appendNotice(COPY.tooLong); return; }

  closeResetConfirm();
  state.lastUserText = text;
  input.value = '';
  updateCounter();
  showWelcome(false);
  appendMessage({ id: uid(), role: 'user', text });
  scrollToBottom(true);

  await runLiveResponse(text);
}

function stopStreaming() {
  if (state.abort) {
    try { state.abort.abort(new Error('stopped')); } catch {}
  }
}

function markStopped(msgObj, contentEl, acc) {
  if (!contentEl) return;
  contentEl.innerHTML = renderMarkdown(acc || '') + '<p class="ll-msg__error">' + escapeHtml(COPY.stopped) + '</p>';
  msgObj.text = acc || '';
  contentEl.removeAttribute('aria-hidden');
  announce('Response stopped.');
}

async function runLiveResponse(text) {
  state.busy = true;
  panel.setAttribute('aria-busy', 'true');
  setStatus('thinking');
  syncComposer();

  const typing = appendTyping();
  const controller = new AbortController();
  state.abort = controller;

  let totalTimer = null;
  let idleTimer = null;
  let gotFirst = false;
  let acc = '';
  let msgObj = null;
  let contentEl = null;
  let stopped = false;

  const resetIdle = () => {
    clearTimeout(idleTimer);
    idleTimer = setTimeout(() => { try { controller.abort(new Error('idle')); } catch {} }, CONFIG.IDLE_TIMEOUT_MS);
  };
  const clearTimers = () => { clearTimeout(totalTimer); clearTimeout(idleTimer); };
  const finish = (nextStatus) => {
    clearTimers();
    removeTyping();
    state.busy = false;
    state.streaming = false;
    state.abort = null;
    panel.setAttribute('aria-busy', 'false');
    if (nextStatus) setStatus(nextStatus);
    syncComposer();
  };

  totalTimer = setTimeout(() => { try { controller.abort(new Error('timeout')); } catch {} }, CONFIG.REQUEST_TIMEOUT_MS);

  try {
    const body = JSON.stringify({ message: text, session_id: getOrCreateSession() });
    const res = await fetch(CONFIG.API_URL + '/chat/stream', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Accept': 'text/event-stream' },
      body,
      signal: controller.signal,
    });

    if (!res.ok || !res.body) {
      if (res.status === 429) {
        finish('rate_limited');
        appendNotice(COPY.stripRate);
        startRateCooldown(CONFIG.RATE_COOLDOWN_S);
        return;
      }
      if (res.status === 503) {
        finish('waking');
        appendNotice(COPY.wakingError, { retry: true, onRetry: retryLast });
        state.healthAttempts++;
        scheduleHealthRetry();
        return;
      }
      finish('error');
      appendNotice(COPY.genericError, { retry: true, onRetry: retryLast });
      return;
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    resetIdle();

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      resetIdle();
      buffer += decoder.decode(value, { stream: true });
      buffer = buffer.replace(/\r\n/g, '\n');
      let idx;
      while ((idx = buffer.indexOf('\n\n')) !== -1) {
        const rawEvent = buffer.slice(0, idx);
        buffer = buffer.slice(idx + 2);
        const dataLines = rawEvent.split('\n')
          .filter((l) => l.startsWith('data:'))
          .map((l) => l.slice(5).replace(/^ /, ''));
        if (!dataLines.length) continue;
        let payload;
        try { payload = JSON.parse(dataLines.join('\n')); } catch { continue; }

        if (payload.type === 'meta') {
          if (payload.session_id) { state.sessionId = payload.session_id; saveSession(payload.session_id); }
          continue;
        }
        if (payload.type === 'token' || payload.type === 'error') {
          if (!gotFirst) {
            gotFirst = true;
            removeTyping();
            setStatus('streaming');
            state.streaming = true;
            syncComposer();
            msgObj = { id: uid(), role: 'assistant', text: '' };
            const refs = appendMessage(msgObj, { scroll: true });
            contentEl = refs.content;
            // Do not let every token reach the live region; announce once at the end.
            contentEl.setAttribute('aria-hidden', 'true');
          }
          acc += String(payload.content || '');
          msgObj.text = acc;
          contentEl.innerHTML = renderMarkdown(acc);
          scrollToBottom(false);
          continue;
        }
        if (payload.type === 'done') continue;
      }
    }

    removeTyping();
    if (!gotFirst) {
      finish('ready');
      appendNotice(COPY.empty);
      return;
    }
    if (contentEl && contentEl.getAttribute('aria-hidden') === 'true') contentEl.removeAttribute('aria-hidden');
    msgObj.text = acc;
    finish('ready');
    scrollToBottom(false);
    announce('Assistant response received.');
  } catch (err) {
    const aborted = err && (err.name === 'AbortError' || /abort|stopped|timeout|idle/i.test(String(err && err.message)));
    removeTyping();
    if (gotFirst) {
      stopped = aborted && acc.length > 0;
      if (contentEl) contentEl.removeAttribute('aria-hidden');
      if (stopped) {
        markStopped(msgObj, contentEl, acc);
        finish('ready');
        return;
      }
      finish('ready');
      if (aborted) {
        appendNotice(COPY.genericError, { retry: true, onRetry: retryLast });
      }
      return;
    }
    finish(null);
    if (aborted) {
      // Stopped or timed out before any text arrived.
      appendNotice(COPY.stopped);
      setStatus('ready');
      return;
    }
    if (!isOnline()) { setStatus('offline'); appendNotice(COPY.stripOffline); return; }
    setStatus('error');
    appendNotice(COPY.genericError, { retry: true, onRetry: retryLast });
  }
}

function retryLast() {
  const last = messagesEl.lastElementChild;
  if (last && last.classList.contains('ll-notice')) last.remove();
  if (state.lastUserText) {
    const lastMsg = state.messages[state.messages.length - 1];
    if (lastMsg && lastMsg.role === 'user' && lastMsg.text === state.lastUserText) {
      state.busy = false;
      state.streaming = false;
      runLiveResponse(state.lastUserText);
    } else {
      handleSend(state.lastUserText);
    }
  } else {
    startHealthCheck();
  }
}

// ---------- Reset ----------
function openResetConfirm() {
  if (!hasConversation() && !state.busy) { resetConversation(); return; }
  confirmBox.hidden = false;
  state.confirmReset = true;
  confirmYes.focus({ preventScroll: true });
}
function closeResetConfirm() {
  confirmBox.hidden = true;
  state.confirmReset = false;
}

async function resetConversation() {
  closeResetConfirm();
  stopStreaming();
  removeTyping();
  clearInterval(state.cooldownTimer);
  state.cooldownTimer = null;
  state.busy = false;
  state.streaming = false;
  state.abort = null;
  panel.setAttribute('aria-busy', 'false');
  state.messages = [];
  Array.from(messagesEl.children).forEach((ch) => {
    if (ch.id !== 'll-chat-welcome' && ch.id !== 'll-chat-new') ch.remove();
  });
  showWelcome(true);
  showNewPill(false);
  state.followScroll = true;

  const old = state.sessionId;
  state.sessionId = newSessionId();
  saveSession(state.sessionId);

  if (old) {
    try {
      fetch(CONFIG.API_URL + '/chat/reset', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: old }),
      }).catch(() => {});
    } catch {}
  }

  setStatus(isOnline() ? 'ready' : 'offline');
  input.value = '';
  updateCounter();
  syncComposer();
  messagesEl.scrollTop = 0;
  announce('Conversation cleared.');
  if (!isMobileSheet()) input.focus({ preventScroll: true });
}

// ---------- Events ----------
function bindEvents() {
  launcher.addEventListener('click', () => { state.open ? closePanel() : openPanel(); });
  closeBtn.addEventListener('click', closePanel);
  resetBtn.addEventListener('click', openResetConfirm);
  confirmCancel.addEventListener('click', () => { closeResetConfirm(); restoreFocus(true); });
  confirmYes.addEventListener('click', resetConversation);
  retryBtn.addEventListener('click', () => { startHealthCheck(); });

  form.addEventListener('submit', (e) => {
    e.preventDefault();
    if (state.streaming) { stopStreaming(); return; }
    handleSend();
  });

  input.addEventListener('input', () => { updateCounter(); syncComposer(); });

  panel.querySelectorAll('[data-prompt]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const text = btn.getAttribute('data-prompt') || '';
      if (!text || isBlockingStatus()) return;
      handleSend(text);
    });
  });

  messagesEl.addEventListener('scroll', () => {
    state.followScroll = distanceFromBottom() < 80;
    if (state.followScroll) showNewPill(false);
    else if (state.streaming) showNewPill(true);
  }, { passive: true });

  if (newBtn) {
    newBtn.addEventListener('click', () => {
      scrollToBottom(true);
      input.focus({ preventScroll: true });
    });
  }

  document.addEventListener('keydown', trapFocus);

  document.addEventListener('pointerdown', (e) => {
    if (!state.open || isMobileSheet()) return;
    if (panel.contains(e.target) || launcher.contains(e.target)) return;
    closePanel();
  });

  window.addEventListener('online', () => { if (state.status === 'offline') startHealthCheck(); });
  window.addEventListener('offline', () => setStatus('offline'));
  window.addEventListener('resize', syncModality);

  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && state.open && (state.status === 'waking' || state.status === 'offline')) {
      startHealthCheck();
    }
  });
}

// ---------- Init ----------
function init() {
  if (!launcher || !panel || !form || !input) return;
  state.sessionId = loadSession();
  updateCounter();
  bindEvents();
  setStatus(isOnline() ? 'connecting' : 'offline');
  syncComposer();

  // Health check once when idle. No polling on the closed launcher.
  if ('requestIdleCallback' in window) {
    requestIdleCallback(() => checkHealth(), { timeout: 1500 });
  } else {
    setTimeout(() => checkHealth(), 800);
  }

  // Manual QA hook (no secrets, no content logged).
  window.__LumeLuxeChat = {
    open: openPanel,
    close: closePanel,
    reset: resetConversation,
    send: (t) => handleSend(t),
    state,
  };
}

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
else init();
