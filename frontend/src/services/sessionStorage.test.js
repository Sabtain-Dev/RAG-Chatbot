import { describe, expect, it, vi } from 'vitest';
import {
  isValidSessionId,
  loadPendingResets,
  loadSession,
  newSessionId,
  queuePendingReset,
  savePendingResets,
  saveSession,
} from './sessionStorage.js';
import { LIMITS, STORAGE_KEYS } from '../config/chatConfig.js';

describe('session storage helpers', () => {
  it('validates session IDs with the backend-compatible pattern', () => {
    expect(isValidSessionId('abc')).toBe(true);
    expect(isValidSessionId('A1_b-2')).toBe(true);
    expect(isValidSessionId('123e4567-e89b-12d3-a456-426614174000')).toBe(true);
    expect(isValidSessionId('')).toBe(false);
    expect(isValidSessionId('-leading')).toBe(false);
    expect(isValidSessionId('has space')).toBe(false);
    expect(isValidSessionId('a'.repeat(65))).toBe(false);
    expect(isValidSessionId(null)).toBe(false);
  });

  it('saves and loads the active session ID', () => {
    saveSession('session-123');
    expect(loadSession()).toBe('session-123');
    expect(localStorage.getItem(STORAGE_KEYS.session)).toBe('session-123');
  });

  it('swallows localStorage read/write failures', () => {
    const broken = {
      getItem: vi.fn(() => {
        throw new Error('denied');
      }),
      setItem: vi.fn(() => {
        throw new Error('full');
      }),
      removeItem: vi.fn(() => {
        throw new Error('denied');
      }),
    };
    expect(loadSession(broken)).toBeNull();
    expect(() => saveSession('id', broken)).not.toThrow();
    expect(loadPendingResets(broken)).toEqual([]);
    expect(() => savePendingResets([{ session_id: 'id', attempts: 0 }], broken)).not.toThrow();
    expect(() => queuePendingReset('id', broken)).not.toThrow();
  });

  it('serializes, filters, de-duplicates and caps pending resets', () => {
    localStorage.setItem(
      STORAGE_KEYS.pendingResets,
      JSON.stringify([
        { session_id: 'good-1', attempts: 1 },
        { session_id: 'bad id', attempts: 0 },
        null,
        { session_id: 'good-2' },
      ]),
    );
    expect(loadPendingResets()).toEqual([
      { session_id: 'good-1', attempts: 1 },
      { session_id: 'good-2', attempts: 0 },
    ]);

    queuePendingReset('good-1');
    expect(loadPendingResets()).toEqual([
      { session_id: 'good-1', attempts: 1 },
      { session_id: 'good-2', attempts: 0 },
    ]);

    for (let i = 0; i < LIMITS.maxPendingResets + 5; i++) {
      queuePendingReset(`session-${i}`);
    }
    const list = loadPendingResets();
    expect(list).toHaveLength(LIMITS.maxPendingResets);
    expect(list[0].session_id).toBe('session-5');

    savePendingResets([]);
    expect(localStorage.getItem(STORAGE_KEYS.pendingResets)).toBeNull();
  });

  it('creates UUIDs when available and falls back without crypto', () => {
    const fixedCrypto = { randomUUID: () => 'uuid-123' };
    expect(newSessionId(fixedCrypto)).toBe('uuid-123');
    const fallback = newSessionId(null);
    expect(fallback).toMatch(/^ll-\d+-[0-9a-f]+$/);
    expect(isValidSessionId(fallback)).toBe(true);
  });
});
