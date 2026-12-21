import { describe, expect, it, vi } from 'vitest';
import {
  DEV_API_PROXY_BASE,
  PRODUCTION_API_URL,
  resolveApiBase,
} from '../config/api.js';
import {
  consumeChatStream,
  openChatStream,
  parseSseEvent,
  requestHealth,
  requestReset,
  StreamHttpError,
} from './chatApi.js';
import { makeStreamResponse, sseEvent } from '../test/apiMocks.js';

describe('resolveApiBase', () => {
  it('prefers VITE_CHAT_API_URL and trims trailing slashes', () => {
    expect(
      resolveApiBase({
        env: { DEV: true, VITE_CHAT_API_URL: ' https://api.example.com/ ' },
        win: { location: { hostname: 'lumeluxe.vercel.app' }, LUMELUXE_CHAT_API_URL: 'https://runtime.example.com' },
      }),
    ).toBe('https://api.example.com');
  });

  it('uses runtime window override when env is absent', () => {
    expect(
      resolveApiBase({
        env: {},
        win: { location: { hostname: 'example.com' }, LUMELUXE_CHAT_API_URL: 'http://runtime.test:9000/' },
      }),
    ).toBe('http://runtime.test:9000');
  });

  it('uses the same-origin /api dev proxy in development for every host, including non-local phones', () => {
    expect(resolveApiBase({ env: { DEV: true }, win: { location: { hostname: 'localhost' } } })).toBe(
      DEV_API_PROXY_BASE,
    );
    expect(resolveApiBase({ env: { DEV: true }, win: { location: { hostname: '127.0.0.1' } } })).toBe(
      DEV_API_PROXY_BASE,
    );
    // Documentation-only TEST-NET addresses represent a phone reaching the PC
    // through a dynamically assigned private LAN address or hostname.
    expect(resolveApiBase({ env: { DEV: true }, win: { location: { hostname: '192.0.2.10' } } })).toBe(
      DEV_API_PROXY_BASE,
    );
    expect(resolveApiBase({ env: { DEV: true }, win: { location: { hostname: '198.51.100.7' } } })).toBe(
      DEV_API_PROXY_BASE,
    );
  });

  it('never points a production build at localhost or a development LAN address', () => {
    for (const hostname of ['lumeluxe.vercel.app', 'localhost', '127.0.0.1', '192.0.2.10']) {
      const resolved = resolveApiBase({
        env: { DEV: false, PROD: true },
        win: { location: { hostname } },
      });
      expect(resolved).toBe(PRODUCTION_API_URL);
      expect(resolved).toMatch(/^https:\/\//);
      expect(resolved).not.toMatch(/localhost|127\.0\.0\.1|192\.168\./);
    }
  });
});

describe('SSE parsing', () => {
  it('parses single and multi-line data blocks and ignores malformed JSON', () => {
    expect(parseSseEvent('data: {"type":"token","content":"hi"}')).toEqual({
      type: 'token',
      content: 'hi',
    });
    expect(parseSseEvent('event: message\ndata: {"a":\ndata: 1}')).toEqual({ a: 1 });
    expect(parseSseEvent('data: not-json')).toBeNull();
    expect(parseSseEvent(': comment')).toBeNull();
  });

  it('handles arbitrary chunk splits, CRLF and multiple events per chunk', async () => {
    const events = [];
    const chunks = [
      'data: {"type":"meta","session_id":"s1","sources_found":true}\r',
      '\n\r\ndata: {"type":"token","content":"Hel',
      'lo"}\n\ndata: {"type":"token","content":" world"}\n\n',
      'data: {"type":"done"}\n\n',
    ];
    const body = makeStreamResponse(chunks);
    const reader = body.body.getReader();
    let chunkCount = 0;
    await consumeChatStream(reader, {
      onChunk: () => {
        chunkCount += 1;
      },
      onEvent: (payload) => {
        events.push(payload);
        return false;
      },
    });
    expect(chunkCount).toBe(chunks.length);
    expect(events).toEqual([
      { type: 'meta', session_id: 's1', sources_found: true },
      { type: 'token', content: 'Hello' },
      { type: 'token', content: ' world' },
      { type: 'done' },
    ]);
  });

  it('flushes a trailing SSE frame that arrives without a final blank-line separator', async () => {
    const events = [];
    const body = makeStreamResponse([
      'data: {"type":"meta","session_id":"s1","sources_found":false}\n\n',
      'data: {"type":"token","content":"Tail"}\n\n',
      'data: {"type":"done"}',
    ]);
    const reader = body.body.getReader();
    await consumeChatStream(reader, {
      onEvent: (payload) => {
        events.push(payload);
        return false;
      },
    });
    expect(events).toEqual([
      { type: 'meta', session_id: 's1', sources_found: false },
      { type: 'token', content: 'Tail' },
      { type: 'done' },
    ]);
  });

  it('stops and cancels the reader when onEvent requests it (SSE error frame)', async () => {
    const body = makeStreamResponse([
      sseEvent({ type: 'token', content: 'partial' }),
      sseEvent({ type: 'error', content: 'friendly error' }),
      sseEvent({ type: 'token', content: 'should-not-process' }),
    ]);
    const reader = body.body.getReader();
    const seen = [];
    await consumeChatStream(reader, {
      onEvent: (payload) => {
        seen.push(payload);
        return payload.type === 'error';
      },
    });
    expect(seen).toHaveLength(2);
    expect(seen[1].content).toBe('friendly error');
    expect(body.__wasCancelled()).toBe(true);
  });
});

describe('API requests', () => {
  it('requestHealth uses GET /health with no-store and resolves on ok', async () => {
    const fetchImpl = vi.fn(async () => ({ ok: true, status: 200 }));
    const result = await requestHealth({ apiBase: 'http://api.test', fetchImpl });
    expect(result).toEqual({ ok: true, status: 200 });
    const [url, options] = fetchImpl.mock.calls[0];
    expect(url).toBe('http://api.test/health');
    expect(options.method).toBe('GET');
    expect(options.cache).toBe('no-store');
    expect(options.signal).toBeInstanceOf(AbortSignal);
  });

  it('requestHealth times out via AbortSignal', async () => {
    const fetchImpl = vi.fn(
      (url, options) =>
        new Promise((resolve, reject) => {
          options.signal.addEventListener('abort', () => reject(options.signal.reason));
        }),
    );
    await expect(
      requestHealth({ apiBase: 'http://api.test', fetchImpl, timeoutMs: 10 }),
    ).rejects.toThrow(/timeout/);
  });

  it('requestReset posts session_id with keepalive and throws on non-OK', async () => {
    const fetchImpl = vi.fn(async () => ({ ok: true, status: 200 }));
    await requestReset({ apiBase: 'http://api.test', sessionId: 'abc', fetchImpl });
    const [url, options] = fetchImpl.mock.calls[0];
    expect(url).toBe('http://api.test/chat/reset');
    expect(options.method).toBe('POST');
    expect(options.keepalive).toBe(true);
    expect(JSON.parse(options.body)).toEqual({ session_id: 'abc' });

    const failing = vi.fn(async () => ({ ok: false, status: 500 }));
    await expect(
      requestReset({ apiBase: 'http://api.test', sessionId: 'abc', fetchImpl: failing }),
    ).rejects.toThrow('reset_failed');
  });

  it('openChatStream sends the exact streaming contract and returns a reader', async () => {
    const body = makeStreamResponse([sseEvent({ type: 'done' })]);
    const fetchImpl = vi.fn(async () => body);
    const controller = new AbortController();
    const reader = await openChatStream({
      apiBase: 'http://api.test',
      message: 'hello',
      sessionId: 'sess-1',
      signal: controller.signal,
      fetchImpl,
    });
    expect(typeof reader.read).toBe('function');
    const [url, options] = fetchImpl.mock.calls[0];
    expect(url).toBe('http://api.test/chat/stream');
    expect(options.method).toBe('POST');
    expect(options.headers).toEqual({
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
    });
    expect(JSON.parse(options.body)).toEqual({ message: 'hello', session_id: 'sess-1' });
    expect(options.signal).toBe(controller.signal);
  });

  it('openChatStream throws StreamHttpError with status for non-OK or missing body', async () => {
    const fetchImpl = vi.fn(async () => ({ ok: false, status: 503, body: null }));
    await expect(
      openChatStream({ apiBase: 'http://api.test', message: 'x', sessionId: 's', fetchImpl }),
    ).rejects.toBeInstanceOf(StreamHttpError);
    const failing = vi.fn(async () => ({ ok: true, status: 200, body: null }));
    await expect(
      openChatStream({ apiBase: 'http://api.test', message: 'x', sessionId: 's', fetchImpl: failing }),
    ).rejects.toMatchObject({ status: 200 });
  });
});
