/**
 * API transport layer for the existing backend contract:
 *   GET  /health
 *   POST /chat/stream  (SSE: meta | token | done | error)
 *   POST /chat/reset
 *
 * The backend code and contracts are unchanged.
 */
import { LIMITS } from '../config/chatConfig.js';
import { resolveApiBase } from '../config/api.js';

export class StreamHttpError extends Error {
  constructor(status) {
    super('stream_http_' + status);
    this.name = 'StreamHttpError';
    this.status = status;
  }
}

export class ResetRequestError extends Error {
  constructor() {
    super('reset_failed');
    this.name = 'ResetRequestError';
  }
}

function defaultFetch(...args) {
  return fetch(...args);
}

/**
 * GET /health with a bounded timeout. An external AbortSignal may be supplied
 * so callers can supersede/unmount in-flight checks.
 */
export async function requestHealth({
  apiBase = resolveApiBase(),
  fetchImpl = defaultFetch,
  timeoutMs = LIMITS.healthTimeoutMs,
  signal,
} = {}) {
  const controller = new AbortController();
  let externalHandler;

  if (signal) {
    if (signal.aborted) {
      controller.abort(signal.reason);
    } else {
      externalHandler = () => controller.abort(signal.reason);
      signal.addEventListener('abort', externalHandler, { once: true });
    }
  }

  const timer = setTimeout(() => {
    try {
      controller.abort(new Error('timeout'));
    } catch {
      // ignore
    }
  }, timeoutMs);

  try {
    const res = await fetchImpl(`${apiBase}/health`, {
      method: 'GET',
      cache: 'no-store',
      signal: controller.signal,
    });
    return { ok: Boolean(res.ok), status: res.status };
  } finally {
    clearTimeout(timer);
    if (signal && externalHandler) {
      signal.removeEventListener('abort', externalHandler);
    }
  }
}

/**
 * POST /chat/reset for one old session ID. Uses keepalive so an offline-queued
 * reset can still complete if the page is being dismissed.
 */
export async function requestReset({
  sessionId,
  apiBase = resolveApiBase(),
  fetchImpl = defaultFetch,
}) {
  const res = await fetchImpl(`${apiBase}/chat/reset`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ session_id: sessionId }),
    keepalive: true,
  });
  if (!res.ok) throw new ResetRequestError();
  return true;
}

/**
 * Open the streaming endpoint and return its ReadableStreamDefaultReader.
 * Throws StreamHttpError for non-OK responses or a missing body.
 */
export async function openChatStream({
  message,
  sessionId,
  apiBase = resolveApiBase(),
  signal,
  fetchImpl = defaultFetch,
}) {
  const res = await fetchImpl(`${apiBase}/chat/stream`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
    },
    body: JSON.stringify({ message, session_id: sessionId }),
    signal,
  });

  if (!res.ok || !res.body) {
    throw new StreamHttpError(res.status);
  }
  return res.body.getReader();
}

/**
 * Parse one raw SSE block into a JSON payload. Unparseable blocks are ignored,
 * matching the resilient streaming behaviour of the baseline frontend.
 */
export function parseSseEvent(rawEvent) {
  const dataLines = String(rawEvent)
    .split('\n')
    .filter((line) => line.startsWith('data:'))
    .map((line) => line.slice(5).replace(/^ /, ''));
  if (!dataLines.length) return null;
  try {
    return JSON.parse(dataLines.join('\n'));
  } catch {
    return null;
  }
}

/**
 * Consume an SSE reader, invoking onEvent for each parsed payload and onChunk
 * for every network chunk. Returning true from onEvent stops consumption and
 * cancels the reader (used for SSE `error` frames).
 */
export async function consumeChatStream(reader, { onEvent, onChunk } = {}) {
  const decoder = new TextDecoder();
  let buffer = '';
  let stopped = false;

  const processBuffer = async () => {
    let idx;
    while (!stopped && (idx = buffer.indexOf('\n\n')) !== -1) {
      const rawEvent = buffer.slice(0, idx);
      buffer = buffer.slice(idx + 2);
      const payload = parseSseEvent(rawEvent);
      if (!payload) continue;
      const result = onEvent ? await onEvent(payload) : false;
      if (result === true) {
        stopped = true;
        try {
          await reader.cancel();
        } catch {
          // ignore cancel failures
        }
        break;
      }
    }
  };

  const flushRemaining = async () => {
    if (stopped || !buffer.trim()) return;
    const rawEvent = buffer;
    buffer = '';
    const payload = parseSseEvent(rawEvent);
    if (!payload) return;
    const result = onEvent ? await onEvent(payload) : false;
    if (result === true) {
      stopped = true;
      try {
        await reader.cancel();
      } catch {
        // ignore cancel failures
      }
    }
  };

  while (!stopped) {
    const { value, done } = await reader.read();
    if (done) break;
    if (onChunk) onChunk();
    buffer += decoder.decode(value, { stream: true });
    buffer = buffer.replace(/\r\n/g, '\n');
    await processBuffer();
  }

  if (!stopped) {
    buffer += decoder.decode();
    await processBuffer();
    await flushRemaining();
  }
}
