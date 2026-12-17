import '@testing-library/jest-dom/vitest';
import { afterEach } from 'vitest';
import { cleanup } from '@testing-library/react';

// MatchMedia fallback for jsdom (individual tests can override it).
if (typeof window !== 'undefined' && typeof window.matchMedia !== 'function') {
  window.matchMedia = (query) => ({
    matches: false,
    media: query,
    onchange: null,
    addEventListener() {},
    removeEventListener() {},
    addListener() {},
    removeListener() {},
    dispatchEvent() {
      return false;
    },
  });
}

// jsdom's animation frames are not reliable in test mode; use timers.
if (typeof window !== 'undefined') {
  window.requestAnimationFrame = (callback) =>
    setTimeout(() => callback(Date.now()), 0);
  window.cancelAnimationFrame = (id) => clearTimeout(id);
}

// jsdom logs a "Not implemented" error for scrollTo; tests can still spy on it.
if (typeof window !== 'undefined') {
  window.scrollTo = () => {};
}

// Make the initial idle health check deterministic and fast in tests.
if (typeof window !== 'undefined') {
  window.requestIdleCallback = (callback) =>
    setTimeout(() => callback({ didTimeout: false, timeRemaining: () => 50 }), 0);
  window.cancelIdleCallback = (id) => clearTimeout(id);
}

afterEach(() => {
  cleanup();
  try {
    localStorage.clear();
  } catch {
    // ignore
  }
  if (typeof window !== 'undefined') {
    delete window.LUMELUXE_CHAT_API_URL;
    delete window.__LumeLuxeChat;
  }
});
