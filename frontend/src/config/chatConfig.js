/**
 * Chat configuration, limits, and customer-facing copy.
 * Values mirror the verified Stage 3 baseline contract (frontend/chatbot.js)
 * without changing any backend endpoint or protocol.
 */
export const STORAGE_KEYS = Object.freeze({
  session: 'lumeluxe_chat_session_id',
  pendingResets: 'lumeluxe_chat_pending_resets',
});

export const LIMITS = Object.freeze({
  maxPendingResets: 10,
  resetMaxAttempts: 3,
  resetRetryDelaysMs: Object.freeze([2000, 5000, 10000]),
  maxMessage: 500,
  counterThreshold: 450,
  healthTimeoutMs: 8000,
  requestTimeoutMs: 60000,
  idleTimeoutMs: 20000,
  rateCooldownS: 15,
  healthRetryDelaysMs: Object.freeze([2000, 4000, 8000, 15000, 30000]),
  newMessageThresholdPx: 80,
  mobileBreakpointQuery:
    '(max-width: 639px), (max-height: 520px) and (pointer: coarse)',
});

export const COPY = Object.freeze({
  connecting: 'Connecting',
  ready: 'Online',
  waking: 'Waking up',
  offline: 'Offline',
  error: 'Online',
  stripConnecting: 'Connecting to the assistant…',
  stripWaking: 'The assistant is waking up. This can take up to a minute.',
  stripError: 'Something went wrong. Please try again.',
  stripOffline: 'You appear to be offline. Check your connection.',
  stripUnreachable:
    'The assistant is unavailable right now. Check your connection and try again.',
  stripUnavailable:
    'The assistant is unavailable right now. Please try again shortly.',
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
  tooLong: 'Please keep your message under 500 characters.',
  inputPlaceholder: 'Ask about a product or your order…',
  confirmReset:
    'Start a new conversation? This clears the current messages now and starts a new session. The old server session is reset when online.',
  announceReceived: 'Assistant response received.',
  announceStopped: 'Response stopped.',
  announceCleared: 'Conversation cleared. New session started.',
  disclaimer:
    'AI-generated answers may be inaccurate. Please verify details before ordering.',
  // retention:
  //   'Browser keeps only a random session ID and old session IDs queued for reset while offline. Messages stay in this tab and briefly in server RAM (up to 6 per session, 30-minute idle expiry, 500 sessions max; a restart clears all). Start over clears this chat now and resets the old session when online; it never deletes other sessions.',
});

export const PROMPTS = Object.freeze([
  'What are the benefits of your skin care products?',
  'What hair care products do you have?',
  'How can I contact Lume Luxe?',
]);

export const LINKS = Object.freeze({
  website: 'https://lumeluxe.pk',
  whatsapp:
    'https://wa.me/923316640555?text=Hello!%20I%20would%20like%20to%20place%20an%20order.%20Please%20guide%20me%20with%20the%20details.',
  privacy: 'https://lumeluxe.pk/about#privacy-policy',
});

export const STATUS_DISPLAY = Object.freeze({
  connecting: COPY.connecting,
  ready: COPY.ready,
  waking: COPY.waking,
  offline: COPY.offline,
  unreachable: COPY.offline,
  unavailable: COPY.offline,
  error: COPY.error,
  thinking: COPY.ready,
  streaming: COPY.ready,
  rate_limited: COPY.ready,
});

export const BLOCKING_STATUSES = Object.freeze([
  'connecting',
  'waking',
  'offline',
  'unreachable',
  'unavailable',
  'rate_limited',
]);

export function isBlockingStatus(status) {
  return BLOCKING_STATUSES.includes(status);
}

export function statusDotState(status) {
  if (status === 'unreachable' || status === 'unavailable') return 'offline';
  if (
    status === 'thinking' ||
    status === 'streaming' ||
    status === 'rate_limited' ||
    status === 'error'
  ) {
    return 'ready';
  }
  return status;
}
