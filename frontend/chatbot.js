/**
 * LumeLuxe AI Assistant — Stage 2 standalone frontend.
 *
 * Preserved contract (unchanged backend):
 *   GET  /health
 *   POST /chat/stream  { message, session_id } -> SSE: meta | token | done | error
 *   POST /chat/reset   { session_id }
 *
 * No mock replies and no fixture products: every answer, price and availability
 * value shown in the UI comes from the API response. Phase 1 product answers
 * are text-only (D6): no product cards are rendered (see
 * doc-agent/Lumeluxe-Audit/11-STAGE-3-INTEGRATION-REPORT.md).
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
  PENDING_RESETS_KEY: 'lumeluxe_chat_pending_resets',
  MAX_PENDING_RESETS: 10,
  RESET_MAX_ATTEMPTS: 3,
  RESET_RETRY_DELAYS_MS: [2000, 5000, 10000],
  MAX_MESSAGE: 500,
  HEALTH_TIMEOUT_MS: 8000,
  REQUEST_TIMEOUT_MS: 60000,
  IDLE_TIMEOUT_MS: 20000,
  RATE_COOLDOWN_S: 15,
};

const COPY = {
  connecting: 'Connecting',
  ready: 'Online',
  waking: 'Waking up',
  offline: 'Offline',
  error: 'Online',
  stripConnecting: 'Connecting to the assistant…',
  stripWaking: 'The assistant is waking up. This can take up to a minute.',
  stripError: 'Something went wrong. Please try again.',
  stripOffline: 'You appear to be offline. Check your connection.',
  stripRate: 'You are sending messages a little too quickly. Please wait a moment.',
  thinking: 'Checking the store information…',
  stopped: 'Response stopped — this answer is incomplete.',
  incomplete: 'This response was interrupted and may be incomplete.',
  empty: 'I could not find that in the store information. Our team can help on WhatsApp.',
  emptyStream: 'No response was received. Please try again.',
  genericError: 'Something went wrong. Please try again.',
  wakingError: 'The assistant is still waking up. Please try again in a moment.',
  sourceNote: 'Based on store information',
  timeout: 'The response took too long. Please try again.',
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
  resetting: false,
  resetFlushTimer: null,
  resetLockedScrollY: 0,
  scrollLocked: false,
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
    if (u.protocol === 'https:') return u.href;
    if (u.protocol === 'http:' && u.origin === window.location.origin) return u.href;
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

// ---------- Pending old-session resets (C2) ----------
// Start over never reuses the old ID and never claims the server deleted data
// it did not confirm. Old session IDs are queued locally (session IDs only,
// never message content) and reset with bounded retries when online.
let pendingResetCache = null;

function isValidSessionId(id) {
  return typeof id === 'string' && /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(id);
}

function loadPendingResets() {
  if (pendingResetCache) return pendingResetCache;
  let list = [];
  try {
    const raw = localStorage.getItem(CONFIG.PENDING_RESETS_KEY);
    if (raw) list = JSON.parse(raw);
  } catch {}
  if (!Array.isArray(list)) list = [];
  list = list
    .filter((item) => item && isValidSessionId(item.session_id))
    .map((item) => ({
      session_id: item.session_id,
      attempts: Number.isFinite(item.attempts) ? item.attempts : 0,
    }))
    .slice(-CONFIG.MAX_PENDING_RESETS);
  pendingResetCache = list;
  return list;
}

function savePendingResets(list) {
  pendingResetCache = list.slice(-CONFIG.MAX_PENDING_RESETS);
  try {
    if (pendingResetCache.length) {
      localStorage.setItem(CONFIG.PENDING_RESETS_KEY, JSON.stringify(pendingResetCache));
    } else {
      localStorage.removeItem(CONFIG.PENDING_RESETS_KEY);
    }
  } catch {}
}

function queuePendingReset(sessionId) {
  if (!isValidSessionId(sessionId)) return;
  const list = loadPendingResets();
  if (!list.some((item) => item.session_id === sessionId)) {
    list.push({ session_id: sessionId, attempts: 0 });
  }
  savePendingResets(list);
}

async function sendResetRequest(sessionId) {
  const res = await fetch(CONFIG.API_URL + '/chat/reset', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ session_id: sessionId }),
    keepalive: true,
  });
  if (!res.ok) throw new Error('reset_failed');
  return true;
}

async function flushPendingResets() {
  if (state.resetting || !isOnline()) return;
  const list = loadPendingResets();
  if (!list.length) return;
  state.resetting = true;
  const remaining = [];
  let failed = false;
  for (const item of list) {
    try {
      await sendResetRequest(item.session_id);
    } catch {
      item.attempts = (item.attempts || 0) + 1;
      if (item.attempts < CONFIG.RESET_MAX_ATTEMPTS) {
        remaining.push(item);
        failed = true;
      }
    }
  }
  state.resetting = false;
  savePendingResets(remaining);
  if (failed && remaining.length) {
    const nextAttempt = Math.min.apply(null, remaining.map((item) => item.attempts));
    const delay = CONFIG.RESET_RETRY_DELAYS_MS[Math.min(nextAttempt - 1, CONFIG.RESET_RETRY_DELAYS_MS.length - 1)];
    clearTimeout(state.resetFlushTimer);
    state.resetFlushTimer = setTimeout(() => { flushPendingResets(); }, delay);
  }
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

function setSourceNote(refs, found) {
  if (!refs || !refs.bubble) return;
  let note = refs.bubble.querySelector('.ll-msg__source');
  if (found === true) {
    if (!note) {
      note = document.createElement('p');
      note.className = 'll-msg__source';
      note.textContent = COPY.sourceNote;
      refs.bubble.appendChild(note);
    }
  } else if (note) {
    note.remove();
  }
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
  }

  row.appendChild(bubble);
  insertMessageNode(row);
  showWelcome(false);
  if (scroll) scrollToBottom(state.followScroll ? false : true);
  const refs = { row, bubble, content };
  if (msg.role === 'assistant') setSourceNote(refs, msg.sourcesFound === true);
  return refs;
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
  const dotState = (next === 'thinking' || next === 'streaming' || next === 'rate_limited' || next === 'error') ? 'ready' : next;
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
function lockBodyScroll() {
  if (state.scrollLocked) return;
  state.resetLockedScrollY = window.scrollY || window.pageYOffset || document.documentElement.scrollTop || 0;
  state.scrollLocked = true;
  document.documentElement.classList.add('ll-scroll-locked');
  document.body.classList.add('ll-scroll-locked');
  document.body.style.top = '-' + state.resetLockedScrollY + 'px';
}

function unlockBodyScroll() {
  if (!state.scrollLocked) return;
  state.scrollLocked = false;
  document.documentElement.classList.remove('ll-scroll-locked');
  document.body.classList.remove('ll-scroll-locked');
  document.body.style.top = '';
  window.scrollTo(0, state.resetLockedScrollY);
}

function syncViewport() {
  if (!isMobileSheet() || !state.open) {
    panel.style.removeProperty('--ll-vv-height');
    panel.style.removeProperty('--ll-vv-top');
    return;
  }
  const vv = window.visualViewport;
  if (vv) {
    panel.style.setProperty('--ll-vv-height', Math.max(240, Math.round(vv.height)) + 'px');
    panel.style.setProperty('--ll-vv-top', Math.round(vv.offsetTop) + 'px');
  } else {
    panel.style.removeProperty('--ll-vv-height');
    panel.style.removeProperty('--ll-vv-top');
  }
  if (state.followScroll) {
    requestAnimationFrame(() => scrollToBottom(true));
  }
}

function syncModality() {
  if (!state.open) { unlockBodyScroll(); return; }
  if (isMobileSheet()) {
    panel.setAttribute('aria-modal', 'true');
    lockBodyScroll();
    // The sheet covers the launcher; remove it from the tab order as well.
    launcher.hidden = true;
    syncViewport();
  } else {
    panel.setAttribute('aria-modal', 'false');
    unlockBodyScroll();
    panel.style.removeProperty('--ll-vv-height');
    panel.style.removeProperty('--ll-vv-top');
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
  if (!state.healthTimer && isOnline() &&
      (state.status === 'connecting' || state.status === 'waking' || state.status === 'offline')) {
    startHealthCheck();
  }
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
  unlockBodyScroll();
  panel.style.removeProperty('--ll-vv-height');
  panel.style.removeProperty('--ll-vv-top');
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

function markIncomplete(msgObj, contentEl, acc, label) {
  if (!contentEl) return;
  contentEl.innerHTML = renderMarkdown(acc || '') + '<p class="ll-msg__error">' + escapeHtml(label || COPY.incomplete) + '</p>';
  if (msgObj) msgObj.text = acc || '';
  contentEl.removeAttribute('aria-hidden');
}

function markStopped(msgObj, contentEl, acc) {
  markIncomplete(msgObj, contentEl, acc, COPY.stopped);
  announce('Response stopped.');
}

async function runLiveResponse(text) {
  state.busy = true;
  state.followScroll = true;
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
  let msgRefs = null;
  let contentEl = null;
  let sourcesFound = false;
  let streamError = null;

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

    readLoop:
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
          sourcesFound = payload.sources_found === true;
          if (msgObj) {
            msgObj.sourcesFound = sourcesFound;
            setSourceNote(msgRefs, sourcesFound);
          }
          continue;
        }
        if (payload.type === 'token') {
          if (!gotFirst) {
            gotFirst = true;
            removeTyping();
            setStatus('streaming');
            state.streaming = true;
            syncComposer();
            msgObj = { id: uid(), role: 'assistant', text: '', sourcesFound };
            msgRefs = appendMessage(msgObj, { scroll: true });
            contentEl = msgRefs.content;
            // Do not let every token reach the live region; announce once at the end.
            contentEl.setAttribute('aria-hidden', 'true');
          }
          acc += String(payload.content || '');
          msgObj.text = acc;
          contentEl.innerHTML = renderMarkdown(acc);
          scrollToBottom(false);
          continue;
        }
        if (payload.type === 'error') {
          streamError = String(payload.content || COPY.genericError);
          try { await reader.cancel(); } catch {}
          break readLoop;
        }
        if (payload.type === 'done') continue;
      }
    }

    removeTyping();
    if (streamError) {
      if (gotFirst && contentEl && acc.length > 0) {
        markIncomplete(msgObj, contentEl, acc, COPY.incomplete);
      }
      finish('error');
      appendNotice(streamError, { retry: true, onRetry: retryLast });
      return;
    }
    if (!gotFirst) {
      finish('ready');
      appendNotice(COPY.emptyStream, { retry: true, onRetry: retryLast });
      return;
    }
    if (contentEl && contentEl.getAttribute('aria-hidden') === 'true') contentEl.removeAttribute('aria-hidden');
    msgObj.text = acc;
    finish('ready');
    scrollToBottom(false);
    announce('Assistant response received.');
  } catch (err) {
    const reasonMsg = String((controller.signal.reason && controller.signal.reason.message) || '');
    const userStopped = reasonMsg === 'stopped' || /stopped/i.test(String(err && err.message));
    const timedOut = reasonMsg === 'timeout' || reasonMsg === 'idle' || /timeout|idle/i.test(String(err && err.message));
    removeTyping();
    if (gotFirst && acc.length > 0 && contentEl && msgObj) {
      markIncomplete(msgObj, contentEl, acc, userStopped ? COPY.stopped : COPY.incomplete);
      finish(userStopped ? 'ready' : 'error');
      if (userStopped) {
        appendNotice(COPY.stopped, { retry: true, onRetry: retryLast });
      } else {
        appendNotice(timedOut ? COPY.timeout : COPY.genericError, { retry: true, onRetry: retryLast });
      }
      return;
    }
    finish(null);
    if (userStopped) {
      // Stopped before any text arrived; a retry starts a fresh response.
      appendNotice(COPY.stopped, { retry: true, onRetry: retryLast });
      setStatus('ready');
      return;
    }
    if (!isOnline()) { setStatus('offline'); appendNotice(COPY.stripOffline, { retry: true, onRetry: retryLast }); return; }
    setStatus('error');
    appendNotice(timedOut ? COPY.timeout : COPY.genericError, { retry: true, onRetry: retryLast });
  }
}

function removeLastNotice() {
  const notices = messagesEl.querySelectorAll('.ll-notice');
  if (notices.length) notices[notices.length - 1].remove();
}

function retryLast() {
  if (!state.lastUserText) { startHealthCheck(); return; }
  removeLastNotice();
  const lastMsg = state.messages[state.messages.length - 1];
  if (lastMsg && lastMsg.role === 'assistant') {
    state.messages.pop();
    const row = messagesEl.querySelector('[data-id="' + lastMsg.id + '"]');
    if (row) row.remove();
  }
  const tail = state.messages[state.messages.length - 1];
  if (tail && tail.role === 'user' && tail.text === state.lastUserText) {
    state.busy = false;
    state.streaming = false;
    runLiveResponse(state.lastUserText);
  } else {
    handleSend(state.lastUserText);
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
  state.lastUserText = '';
  panel.setAttribute('aria-busy', 'false');
  state.messages = [];
  Array.from(messagesEl.children).forEach((ch) => {
    if (ch.id !== 'll-chat-welcome' && ch.id !== 'll-chat-new') ch.remove();
  });
  showWelcome(true);
  showNewPill(false);
  state.followScroll = true;

  const old = state.sessionId || loadSession();
  let nextId = newSessionId();
  while (nextId === old) nextId = newSessionId();
  state.sessionId = nextId;
  saveSession(nextId);

  // Queue the old session reset locally; retry with bounds when online.
  if (old && old !== nextId) {
    queuePendingReset(old);
    if (isOnline()) flushPendingResets().catch(() => {});
  }

  setStatus(isOnline() ? 'ready' : 'offline');
  input.value = '';
  updateCounter();
  syncComposer();
  messagesEl.scrollTop = 0;
  announce('Conversation cleared. New session started.');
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

  window.addEventListener('online', () => {
    if (state.status === 'offline') startHealthCheck();
    flushPendingResets().catch(() => {});
  });
  window.addEventListener('offline', () => setStatus('offline'));
  window.addEventListener('resize', () => { syncModality(); syncViewport(); });
  window.addEventListener('orientationchange', () => { syncModality(); syncViewport(); });

  if (window.visualViewport) {
    window.visualViewport.addEventListener('resize', syncViewport);
    window.visualViewport.addEventListener('scroll', syncViewport);
  }

  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && state.open && (state.status === 'waking' || state.status === 'offline')) {
      startHealthCheck();
    }
    if (document.visibilityState === 'visible' && isOnline()) {
      flushPendingResets().catch(() => {});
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
  if (isOnline()) flushPendingResets().catch(() => {});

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