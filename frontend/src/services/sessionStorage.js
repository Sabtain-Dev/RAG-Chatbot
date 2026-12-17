/**
 * Session ID helpers: pending reset queue operations.
 * Only random session IDs are ever persisted — never message content.
 */
import { LIMITS, STORAGE_KEYS } from '../config/chatConfig.js';

export const SESSION_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/;

function resolveStorage(storage) {
  if (storage) return storage;
  try {
    return typeof localStorage !== 'undefined' ? localStorage : null;
  } catch {
    return null;
  }
}

export function isValidSessionId(id) {
  return typeof id === 'string' && SESSION_ID_PATTERN.test(id);
}

export function loadSession(storage) {
  try {
    const store = resolveStorage(storage);
    return store ? store.getItem(STORAGE_KEYS.session) : null;
  } catch {
    return null;
  }
}

export function saveSession(id, storage) {
  try {
    const store = resolveStorage(storage);
    if (store) store.setItem(STORAGE_KEYS.session, id);
  } catch {
    // localStorage can be unavailable or full (private mode); fail silently.
  }
}

export function newSessionId(cryptoObj) {
  const cryptoApi =
    cryptoObj !== undefined
      ? cryptoObj
      : typeof globalThis !== 'undefined'
        ? globalThis.crypto
        : undefined;

  if (cryptoApi && typeof cryptoApi.randomUUID === 'function') {
    try {
      return cryptoApi.randomUUID();
    } catch {
      // fall through to non-crypto fallback
    }
  }
  return 'll-' + Date.now() + '-' + Math.random().toString(16).slice(2);
}

function normalizePendingList(list) {
  if (!Array.isArray(list)) return [];
  return list
    .filter((item) => item && isValidSessionId(item.session_id))
    .map((item) => ({
      session_id: item.session_id,
      attempts: Number.isFinite(item.attempts) ? item.attempts : 0,
    }))
    .slice(-LIMITS.maxPendingResets);
}

export function loadPendingResets(storage) {
  let list = [];
  try {
    const store = resolveStorage(storage);
    const raw = store ? store.getItem(STORAGE_KEYS.pendingResets) : null;
    if (raw) list = JSON.parse(raw);
  } catch {
    list = [];
  }
  return normalizePendingList(list);
}

export function savePendingResets(list, storage) {
  const normalized = normalizePendingList(list);
  try {
    const store = resolveStorage(storage);
    if (!store) return;
    if (normalized.length) {
      store.setItem(STORAGE_KEYS.pendingResets, JSON.stringify(normalized));
    } else {
      store.removeItem(STORAGE_KEYS.pendingResets);
    }
  } catch {
    // Fail silently; queue retry logic will simply be skipped next time.
  }
}

export function queuePendingReset(sessionId, storage) {
  if (!isValidSessionId(sessionId)) return loadPendingResets(storage);
  const list = loadPendingResets(storage);
  if (!list.some((item) => item.session_id === sessionId)) {
    list.push({ session_id: sessionId, attempts: 0 });
  }
  savePendingResets(list, storage);
  return loadPendingResets(storage);
}
