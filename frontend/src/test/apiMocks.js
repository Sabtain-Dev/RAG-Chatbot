import { vi } from 'vitest';

export function sseEvent(payload) {
  return 'data: ' + JSON.stringify(payload) + '\n\n';
}

/**
 * Build a streaming Response from text chunks. Chunks may be strings or
 * { text, delay } objects. Aborting the supplied signal errors the stream so
 * UI stop/timeout paths behave like a real aborted fetch body.
 */
export function makeStreamResponse(chunks, { signal, status = 200 } = {}) {
  const encoder = new TextEncoder();
  let cancelled = false;
  const stream = new ReadableStream({
    start(controller) {
      let aborted = false;
      const abort = () => {
        if (aborted) return;
        aborted = true;
        try {
          const reason =
            signal && signal.reason instanceof Error
              ? signal.reason
              : new Error('aborted');
          controller.error(reason);
        } catch {
          // stream already closed
        }
      };
      if (signal) {
        if (signal.aborted) {
          abort();
          return;
        }
        signal.addEventListener('abort', abort, { once: true });
      }
      (async () => {
        try {
          for (const chunk of chunks) {
            if (aborted) return;
            if (chunk && typeof chunk === 'object') {
              if (chunk.delay) {
                await new Promise((resolve) => setTimeout(resolve, chunk.delay));
              }
              if (aborted) return;
              controller.enqueue(encoder.encode(chunk.text));
            } else {
              controller.enqueue(encoder.encode(chunk));
            }
          }
          if (!aborted) controller.close();
        } catch (error) {
          try {
            controller.error(error);
          } catch {
            // ignore
          }
        }
      })();
    },
    cancel() {
      cancelled = true;
      return undefined;
    },
  });
  return {
    ok: status >= 200 && status < 300,
    status,
    body: stream,
    __wasCancelled: () => cancelled,
  };
}

/**
 * Install a deterministic API mock for component tests.
 * Returns { fetchImpl, calls } and supports per-endpoint responder overrides.
 */
export function createApiMock({
  health = { ok: true, status: 200 },
  healthResponder,
  streamResponder,
  resetResponder,
} = {}) {
  const calls = { health: [], stream: [], reset: [] };

  const fetchImpl = vi.fn(async (url, options = {}) => {
    const href = String(url);
    if (href.endsWith('/health')) {
      const call = { url: href, options };
      calls.health.push(call);
      if (healthResponder) return healthResponder(call, calls.health.length - 1);
      return { ok: health.ok, status: health.status };
    }
    if (href.endsWith('/chat/stream')) {
      const body = options.body ? JSON.parse(options.body) : null;
      const call = { url: href, options, body };
      calls.stream.push(call);
      if (streamResponder) {
        return streamResponder(call, calls.stream.length - 1);
      }
      return makeStreamResponse(
        [
          sseEvent({
            type: 'meta',
            session_id: body?.session_id,
            sources_found: true,
          }),
          sseEvent({ type: 'token', content: 'Hello ' }),
          sseEvent({ type: 'token', content: '**world**.' }),
          sseEvent({ type: 'done' }),
        ],
        { signal: options.signal },
      );
    }
    if (href.endsWith('/chat/reset')) {
      const body = options.body ? JSON.parse(options.body) : null;
      const call = { url: href, options, body };
      calls.reset.push(call);
      if (resetResponder) {
        return resetResponder(call, calls.reset.length - 1);
      }
      return { ok: true, status: 200 };
    }
    throw new Error('Unexpected fetch URL: ' + href);
  });

  return { fetchImpl, calls };
}

export function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}
