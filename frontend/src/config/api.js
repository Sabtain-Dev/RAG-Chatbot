/**
 * API base resolution.
 *
 * Priority:
 *   1. VITE_CHAT_API_URL (build-time environment configuration)
 *   2. window.LUMELUXE_CHAT_API_URL (runtime override for embedding / QA)
 *   3. http://localhost:8000 for local development hosts
 *   4. Existing deployed backend URL
 *
 * The base URL is public configuration only — never place secrets in VITE_* vars.
 */
export const LOCAL_API_URL = 'http://localhost:8000';
export const PRODUCTION_API_URL =
  'https://lumeluxe-chatbot-6fe84.containers.snapdeploy.app';

function cleanBase(value) {
  return typeof value === 'string' ? value.trim().replace(/\/+$/, '') : '';
}

export function resolveApiBase({
  env = import.meta.env,
  win = typeof window !== 'undefined' ? window : undefined,
} = {}) {
  const fromEnv = cleanBase(env && env.VITE_CHAT_API_URL);
  if (fromEnv) return fromEnv;

  const fromWindow = cleanBase(win && win.LUMELUXE_CHAT_API_URL);
  if (fromWindow) return fromWindow;

  const host = (win && win.location && win.location.hostname) || '';
  if (host === 'localhost' || host === '127.0.0.1' || host === '') {
    return LOCAL_API_URL;
  }
  return PRODUCTION_API_URL;
}
