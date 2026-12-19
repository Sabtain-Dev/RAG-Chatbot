/**
 * API base resolution.
 *
 * Priority:
 *   1. VITE_CHAT_API_URL (explicit public override, e.g. a non-proxied deployment)
 *   2. window.LUMELUXE_CHAT_API_URL (runtime override for embedding / QA)
 *   3. /api — same-origin Vite dev proxy in development. Works on localhost and
 *      on phones using the computer's LAN address, with no LAN IP baked in.
 *   4. PRODUCTION_API_URL — deployed backend for production builds.
 *
 * The base URL is public configuration only — never place secrets in VITE_*.
 */
export const DEV_API_PROXY_BASE = '/api';
export const PRODUCTION_API_URL =
  'https://lumeluxe-chatbot-6fe84.containers.snapdeploy.app';

function cleanBase(value) {
  if (typeof value !== 'string') return '';
  return value.trim().replace(/\/+$/, '');
}

export function resolveApiBase({
  env = import.meta.env,
  win = typeof window !== 'undefined' ? window : undefined,
  isDev = Boolean(env && env.DEV),
} = {}) {
  const fromEnv = cleanBase(env && env.VITE_CHAT_API_URL);
  if (fromEnv) return fromEnv;

  const fromWindow = cleanBase(win && win.LUMELUXE_CHAT_API_URL);
  if (fromWindow) return fromWindow;

  if (isDev) return DEV_API_PROXY_BASE;
  return PRODUCTION_API_URL;
}
