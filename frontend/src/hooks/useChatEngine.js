import { useEffect, useRef, useState } from 'react';
import {
  COPY,
  LIMITS,
  STATUS_DISPLAY,
  isBlockingStatus,
  statusDotState,
} from '../config/chatConfig.js';
import { resolveApiBase } from '../config/api.js';
import {
  consumeChatStream,
  openChatStream,
  requestHealth,
  requestReset,
  StreamHttpError,
} from '../services/chatApi.js';
import {
  loadPendingResets,
  loadSession,
  newSessionId,
  queuePendingReset,
  savePendingResets,
  saveSession,
} from '../services/sessionStorage.js';

let messageCounter = 0;

function uid(prefix = 'msg') {
  messageCounter += 1;
  return `${prefix}-${Date.now().toString(36)}-${messageCounter}-${Math.random()
    .toString(36)
    .slice(2, 7)}`;
}

function isOnline() {
  return typeof navigator === 'undefined' || navigator.onLine !== false;
}

function getAbortReasonMessage(controller) {
  const reason = controller && controller.signal ? controller.signal.reason : null;
  if (reason instanceof Error) return reason.message;
  if (typeof reason === 'string') return reason;
  if (reason && typeof reason.message === 'string') return reason.message;
  return '';
}

function createDistinctSessionId(oldId) {
  let nextId = newSessionId();
  let guard = 0;
  while (nextId === oldId && guard < 10) {
    nextId = newSessionId();
    guard += 1;
  }
  if (nextId === oldId) {
    nextId = `${nextId}-${Math.random().toString(36).slice(2, 8)}`;
  }
  return nextId;
}

/**
 * Owns the conversation state machine, session persistence, health checks,
 * streaming, stop/retry, rate-limit cooldown, and offline reset queue.
 * UI-only concerns (open/close, focus, scroll, viewport) live in ChatWidget.
 */
export function useChatEngine({ apiBase, fetchImpl } = {}) {
  const initialStatus = isOnline() ? 'connecting' : 'offline';

  const [status, setStatusState] = useState(initialStatus);
  const [cooldown, setCooldown] = useState(0);
  const [messages, setMessagesState] = useState([]);
  const [typing, setTypingState] = useState(false);
  const [busy, setBusyState] = useState(false);
  const [streaming, setStreamingState] = useState(false);
  const [inputValue, setInputValueState] = useState('');
  const [confirmReset, setConfirmResetState] = useState(false);
  const [announcement, setAnnouncement] = useState('');

  const statusRef = useRef(initialStatus);
  const messagesRef = useRef([]);
  const busyRef = useRef(false);
  const streamingRef = useRef(false);
  const inputValueRef = useRef('');
  const confirmResetRef = useRef(false);
  const sessionIdRef = useRef(null);
  const lastUserTextRef = useRef('');
  const mountedRef = useRef(true);
  const optionsRef = useRef({ apiBase, fetchImpl });

  const healthAttemptsRef = useRef(0);
  const healthTimerRef = useRef(null);
  const healthSeqRef = useRef(0);
  const healthControllerRef = useRef(null);
  const healthInFlightRef = useRef(false);

  const cooldownTimerRef = useRef(null);
  const resetFlushTimerRef = useRef(null);
  const resettingRef = useRef(false);

  const activeRunRef = useRef(null);
  const requestGenerationRef = useRef(0);
  const announceTimerRef = useRef(null);

  // Keep latest options available to timers/async callbacks without re-running effects.
  optionsRef.current = { apiBase, fetchImpl };

  function applyStatus(next) {
    statusRef.current = next;
    setStatusState(next);
  }

  function setBusy(value) {
    busyRef.current = value;
    setBusyState(value);
  }

  function setStreaming(value) {
    streamingRef.current = value;
    setStreamingState(value);
  }

  function setTyping(value) {
    setTypingState(value);
  }

  function setConfirmReset(value) {
    confirmResetRef.current = value;
    setConfirmResetState(value);
  }

  function setMessages(nextOrUpdater) {
    const next =
      typeof nextOrUpdater === 'function'
        ? nextOrUpdater(messagesRef.current)
        : nextOrUpdater;
    messagesRef.current = next;
    setMessagesState(next);
  }

  const setInputValue = (value) => {
    const next =
      typeof value === 'string' ? value.slice(0, LIMITS.maxMessage) : '';
    inputValueRef.current = next;
    setInputValueState(next);
  };

  function announce(text) {
    if (announceTimerRef.current) clearTimeout(announceTimerRef.current);
    setAnnouncement('');
    announceTimerRef.current = setTimeout(() => {
      announceTimerRef.current = null;
      if (mountedRef.current) setAnnouncement(text);
    }, 60);
  }

  function clearHealthTimer() {
    if (healthTimerRef.current) {
      clearTimeout(healthTimerRef.current);
      healthTimerRef.current = null;
    }
  }

  // ---------- Health ----------
  async function checkHealth() {
    if (!mountedRef.current) return false;
    if (!isOnline()) {
      applyStatus('offline');
      return false;
    }

    clearHealthTimer();
    if (healthControllerRef.current) {
      try {
        healthControllerRef.current.abort(new Error('superseded'));
      } catch {
        // ignore
      }
    }
    const controller = new AbortController();
    healthControllerRef.current = controller;
    const seq = ++healthSeqRef.current;
    healthInFlightRef.current = true;
    applyStatus('connecting');

    try {
      const res = await requestHealth({
        apiBase: optionsRef.current.apiBase || resolveApiBase(),
        fetchImpl: optionsRef.current.fetchImpl,
        timeoutMs: LIMITS.healthTimeoutMs,
        signal: controller.signal,
      });
      if (!mountedRef.current || seq !== healthSeqRef.current) return false;
      healthInFlightRef.current = false;
      if (healthControllerRef.current === controller) {
        healthControllerRef.current = null;
      }
      if (res.ok) {
        healthAttemptsRef.current = 0;
        clearHealthTimer();
        applyStatus('ready');
        return true;
      }
      healthAttemptsRef.current += 1;
      if (res.status === 503) {
        // 503 means the backend host answered while the service is still
        // waking (for example a sleeping free-tier deployment): keep the
        // existing waking/backoff behaviour.
        applyStatus('waking');
        scheduleHealthRetry();
        return false;
      }
      if (res.status === 502 || res.status === 504) {
        // Gateway could not reach the backend (for example the local Vite
        // proxy when the FastAPI process is down, or an upstream timeout).
        // Retry with backoff, but report unavailable rather than waking.
        applyStatus('unreachable');
        scheduleHealthRetry();
        return false;
      }
      // Any other non-OK response means the endpoint/route or server is not
      // healthy (4xx route/config error or a plain 5xx application error).
      // Do not hammer it with auto retries; show the friendly unavailable
      // strip with a manual Retry.
      clearHealthTimer();
      healthAttemptsRef.current = LIMITS.healthRetryDelaysMs.length + 1;
      applyStatus('unavailable');
      return false;
    } catch {
      if (!mountedRef.current || seq !== healthSeqRef.current) return false;
      healthInFlightRef.current = false;
      if (healthControllerRef.current === controller) {
        healthControllerRef.current = null;
      }
      healthAttemptsRef.current += 1;
      if (!isOnline()) {
        applyStatus('offline');
        return false;
      }
      // Browser online but /health unreachable (backend down, wrong origin or
      // CORS, DNS, or timeout): report a distinct unavailable state, never
      // "waking" or "online".
      applyStatus('unreachable');
      scheduleHealthRetry();
      return false;
    }
  }

  function scheduleHealthRetry() {
    if (!mountedRef.current) return;
    clearHealthTimer();
    const delays = LIMITS.healthRetryDelaysMs;
    if (healthAttemptsRef.current > delays.length) {
      healthTimerRef.current = null;
      return;
    }
    const delay =
      delays[Math.min(healthAttemptsRef.current - 1, delays.length - 1)];
    healthTimerRef.current = setTimeout(() => {
      healthTimerRef.current = null;
      if (mountedRef.current) checkHealth();
    }, delay);
  }

  function startHealthCheck() {
    clearHealthTimer();
    healthAttemptsRef.current = 0;
    return checkHealth();
  }

  function ensureHealthOnOpen() {
    if (!isOnline()) return;
    if (healthTimerRef.current || healthInFlightRef.current) return;
    const current = statusRef.current;
    if (
      current === 'connecting' ||
      current === 'waking' ||
      current === 'offline' ||
      current === 'unreachable' ||
      current === 'unavailable'
    ) {
      startHealthCheck();
    }
  }

  function handleVisibilityVisible(isPanelOpen) {
    if (
      isPanelOpen &&
      (statusRef.current === 'waking' ||
        statusRef.current === 'offline' ||
        statusRef.current === 'unreachable' ||
        statusRef.current === 'unavailable')
    ) {
      startHealthCheck();
    }
    if (isOnline()) flushPendingResets().catch(() => {});
  }

  // ---------- Rate-limit cooldown ----------
  function clearRateCooldown({ updateState = true } = {}) {
    if (cooldownTimerRef.current) {
      clearInterval(cooldownTimerRef.current);
      cooldownTimerRef.current = null;
    }
    if (updateState) setCooldown(0);
  }

  function startRateCooldown(seconds) {
    clearRateCooldown();
    let remaining = seconds;
    const tick = () => {
      if (remaining > 0) {
        setCooldown(remaining);
        remaining -= 1;
        return;
      }
      if (cooldownTimerRef.current) {
        clearInterval(cooldownTimerRef.current);
        cooldownTimerRef.current = null;
      }
      setCooldown(0);
      if (!mountedRef.current) return;
      if (isOnline()) applyStatus('ready');
      else applyStatus('offline');
    };
    tick();
    cooldownTimerRef.current = setInterval(tick, 1000);
  }

  // ---------- Pending old-session resets ----------
  async function flushPendingResets() {
    if (resettingRef.current || !isOnline()) return;
    const snapshot = loadPendingResets();
    if (!snapshot.length) return;
    resettingRef.current = true;
    let failed = false;

    try {
      for (const item of snapshot) {
        try {
          await requestReset({
            sessionId: item.session_id,
            apiBase: optionsRef.current.apiBase || resolveApiBase(),
            fetchImpl: optionsRef.current.fetchImpl,
          });
          const current = loadPendingResets();
          savePendingResets(
            current.filter((entry) => entry.session_id !== item.session_id),
          );
        } catch {
          const current = loadPendingResets();
          const next = [];
          for (const entry of current) {
            if (entry.session_id === item.session_id) {
              const attempts = (entry.attempts || 0) + 1;
              if (attempts < LIMITS.resetMaxAttempts) {
                next.push({ session_id: entry.session_id, attempts });
                failed = true;
              }
            } else {
              next.push(entry);
            }
          }
          savePendingResets(next);
        }
      }
    } finally {
      resettingRef.current = false;
    }

    if (!mountedRef.current) return;
    if (failed) {
      const remaining = loadPendingResets();
      if (remaining.length) {
        const attempted = remaining.filter((item) => (item.attempts || 0) > 0);
        const nextAttempt = attempted.length
          ? Math.min(...attempted.map((item) => item.attempts || 0))
          : 1;
        const delay =
          LIMITS.resetRetryDelaysMs[
            Math.min(nextAttempt - 1, LIMITS.resetRetryDelaysMs.length - 1)
          ];
        if (resetFlushTimerRef.current) {
          clearTimeout(resetFlushTimerRef.current);
        }
        resetFlushTimerRef.current = setTimeout(() => {
          resetFlushTimerRef.current = null;
          if (mountedRef.current) flushPendingResets().catch(() => {});
        }, delay);
      }
    }
  }

  // ---------- Session helpers ----------
  function getOrCreateSessionId() {
    if (sessionIdRef.current) return sessionIdRef.current;
    const existing = loadSession();
    const id = existing || newSessionId();
    sessionIdRef.current = id;
    saveSession(id);
    return id;
  }

  function hasConversation() {
    return messagesRef.current.some(
      (message) => message.role === 'user' || message.role === 'assistant',
    );
  }

  function appendMessageItem(message) {
    setMessages((previous) => [...previous, message]);
  }

  function appendNoticeItem(text, { retry = false } = {}) {
    appendMessageItem({
      id: uid('notice'),
      kind: 'notice',
      role: 'notice',
      text,
      retry,
    });
  }

  function updateAssistantMessage(id, patch) {
    if (!id) return;
    setMessages((previous) =>
      previous.map((message) =>
        message.id === id ? { ...message, ...patch } : message,
      ),
    );
  }

  // ---------- Streaming / generation ----------
  function stopStreaming() {
    const active = activeRunRef.current;
    if (active && active.controller) {
      try {
        active.controller.abort(new Error('stopped'));
      } catch {
        // ignore
      }
    }
  }

  function cancelActiveRun() {
    requestGenerationRef.current += 1;
    const active = activeRunRef.current;
    activeRunRef.current = null;
    if (active) {
      try {
        active.clearTimers();
      } catch {
        // ignore
      }
      try {
        active.controller.abort(new Error('reset'));
      } catch {
        // ignore
      }
    }
  }

  async function runLiveResponse(text) {
    if (!mountedRef.current) return;

    const gen = ++requestGenerationRef.current;
    setBusy(true);
    setStreaming(false);
    setTyping(true);
    applyStatus('thinking');

    const controller = new AbortController();
    let totalTimer = null;
    let idleTimer = null;
    const clearTimers = () => {
      if (totalTimer) {
        clearTimeout(totalTimer);
        totalTimer = null;
      }
      if (idleTimer) {
        clearTimeout(idleTimer);
        idleTimer = null;
      }
    };
    activeRunRef.current = { gen, controller, clearTimers };

    const isCurrent = () =>
      mountedRef.current && gen === requestGenerationRef.current;

    const resetIdle = () => {
      if (idleTimer) clearTimeout(idleTimer);
      idleTimer = setTimeout(() => {
        try {
          controller.abort(new Error('idle'));
        } catch {
          // ignore
        }
      }, LIMITS.idleTimeoutMs);
    };

    const finish = (nextStatus) => {
      if (!isCurrent()) return;
      clearTimers();
      if (activeRunRef.current && activeRunRef.current.gen === gen) {
        activeRunRef.current = null;
      }
      setTyping(false);
      setBusy(false);
      setStreaming(false);
      if (nextStatus) applyStatus(nextStatus);
    };

    totalTimer = setTimeout(() => {
      try {
        controller.abort(new Error('timeout'));
      } catch {
        // ignore
      }
    }, LIMITS.requestTimeoutMs);

    let gotFirst = false;
    let acc = '';
    let assistantId = null;
    let sourcesFound = false;
    let streamError = null;
    let sawDone = false;

    const markIncomplete = (label) => {
      if (!assistantId) return;
      updateAssistantMessage(assistantId, {
        text: acc,
        incompleteLabel: label || COPY.incomplete,
        streaming: false,
      });
    };

    try {
      const sessionId = getOrCreateSessionId();
      const reader = await openChatStream({
        message: text,
        sessionId,
        apiBase: optionsRef.current.apiBase || resolveApiBase(),
        fetchImpl: optionsRef.current.fetchImpl,
        signal: controller.signal,
      });

      if (!isCurrent()) {
        try {
          await reader.cancel();
        } catch {
          // ignore
        }
        return;
      }

      resetIdle();

      await consumeChatStream(reader, {
        onChunk: () => {
          if (isCurrent()) resetIdle();
        },
        onEvent: (payload) => {
          if (!isCurrent()) return true;

          if (payload.type === 'meta') {
            if (payload.session_id) {
              sessionIdRef.current = payload.session_id;
              saveSession(payload.session_id);
            }
            sourcesFound = payload.sources_found === true;
            if (assistantId) {
              updateAssistantMessage(assistantId, { sourcesFound });
            }
            return false;
          }

          if (payload.type === 'token') {
            const chunk = String(payload.content || '');
            if (!gotFirst) {
              gotFirst = true;
              setTyping(false);
              applyStatus('streaming');
              setStreaming(true);
              assistantId = uid('msg');
              acc = chunk;
              appendMessageItem({
                id: assistantId,
                role: 'assistant',
                text: acc,
                sourcesFound,
                incompleteLabel: null,
                streaming: true,
              });
              return false;
            }
            acc += chunk;
            const textSnapshot = acc;
            setMessages((previous) =>
              previous.map((message) =>
                message.id === assistantId
                  ? { ...message, text: textSnapshot }
                  : message,
              ),
            );
            return false;
          }

          if (payload.type === 'error') {
            streamError = String(payload.content || COPY.genericError);
            return true;
          }

          if (payload.type === 'done') {
            // Only an explicit happy-path done frame marks the response complete.
            sawDone = payload.complete !== false;
            return false;
          }

          // Unknown frame types are ignored.
          return false;
        },
      });

      if (!isCurrent()) return;
      setTyping(false);

      if (streamError) {
        if (gotFirst && acc.length > 0) {
          markIncomplete(COPY.incomplete);
        }
        finish('error');
        appendNoticeItem(streamError, { retry: true });
        return;
      }

      if (!gotFirst) {
        finish('ready');
        appendNoticeItem(COPY.emptyStream, { retry: true });
        return;
      }

      if (!sawDone) {
        // The connection closed without an explicit done frame: never show
        // the partial answer as a completed response.
        markIncomplete(COPY.incomplete);
        finish('error');
        appendNoticeItem(COPY.incomplete, { retry: true });
        return;
      }

      updateAssistantMessage(assistantId, {
        text: acc,
        streaming: false,
      });
      finish('ready');
      announce(COPY.announceReceived);
    } catch (error) {
      clearTimers();
      if (activeRunRef.current && activeRunRef.current.gen === gen) {
        activeRunRef.current = null;
      }
      if (!isCurrent()) return;

      if (error instanceof StreamHttpError) {
        if (error.status === 429) {
          finish('rate_limited');
          appendNoticeItem(COPY.stripRate, { retry: false });
          startRateCooldown(LIMITS.rateCooldownS);
          return;
        }
        if (error.status === 503) {
          finish('waking');
          appendNoticeItem(COPY.wakingError, { retry: true });
          healthAttemptsRef.current += 1;
          scheduleHealthRetry();
          return;
        }
        finish('error');
        appendNoticeItem(COPY.genericError, { retry: true });
        return;
      }

      const reasonMessage = getAbortReasonMessage(controller);
      const errorMessage = String(error && error.message);
      const userStopped =
        reasonMessage === 'stopped' || /stopped/i.test(errorMessage);
      const timedOut =
        reasonMessage === 'timeout' ||
        reasonMessage === 'idle' ||
        /timeout|idle/i.test(errorMessage);

      setTyping(false);

      if (gotFirst && acc.length > 0 && assistantId) {
        markIncomplete(userStopped ? COPY.stopped : COPY.incomplete);
        finish(userStopped ? 'ready' : 'error');
        if (userStopped) {
          appendNoticeItem(COPY.stopped, { retry: true });
          announce(COPY.announceStopped);
        } else {
          appendNoticeItem(timedOut ? COPY.timeout : COPY.genericError, {
            retry: true,
          });
        }
        return;
      }

      finish(null);
      if (userStopped) {
        appendNoticeItem(COPY.stopped, { retry: true });
        applyStatus('ready');
        announce(COPY.announceStopped);
        return;
      }
      if (!isOnline()) {
        applyStatus('offline');
        appendNoticeItem(COPY.stripOffline, { retry: true });
        return;
      }
      applyStatus('error');
      appendNoticeItem(timedOut ? COPY.timeout : COPY.genericError, {
        retry: true,
      });
    }
  }

  // ---------- Messaging ----------
  function handleSend(textOverride) {
    const text = (
      typeof textOverride === 'string' ? textOverride : inputValueRef.current
    ).trim();

    if (!text || busyRef.current || streamingRef.current) return undefined;
    if (isBlockingStatus(statusRef.current)) return undefined;
    if (!isOnline()) {
      applyStatus('offline');
      return undefined;
    }
    if (text.length > LIMITS.maxMessage) {
      appendNoticeItem(COPY.tooLong, { retry: false });
      return undefined;
    }

    setConfirmReset(false);
    lastUserTextRef.current = text;
    setInputValue('');
    appendMessageItem({ id: uid('msg'), role: 'user', text });
    return runLiveResponse(text);
  }

  function retryLast() {
    const lastUserText = lastUserTextRef.current;
    if (!lastUserText) {
      startHealthCheck();
      return undefined;
    }

    let next = messagesRef.current.slice();
    for (let i = next.length - 1; i >= 0; i--) {
      if (next[i].kind === 'notice') {
        next.splice(i, 1);
        break;
      }
    }

    const conversation = next.filter(
      (message) =>
        message.role === 'user' ||
        message.role === 'assistant' ||
        message.role === 'system',
    );
    const lastConversationMessage = conversation[conversation.length - 1];
    if (
      lastConversationMessage &&
      lastConversationMessage.role === 'assistant' &&
      lastConversationMessage.incompleteLabel
    ) {
      // Replace only the failed/incomplete assistant response; completed
      // earlier answers and the user's message are preserved.
      next = next.filter(
        (message) => message.id !== lastConversationMessage.id,
      );
    }

    setMessages(next);

    const tailConversation = next
      .filter(
        (message) =>
          message.role === 'user' ||
          message.role === 'assistant' ||
          message.role === 'system',
      )
      .slice(-1)[0];

    if (
      tailConversation &&
      tailConversation.role === 'user' &&
      tailConversation.text === lastUserText
    ) {
      setBusy(false);
      setStreaming(false);
      return runLiveResponse(lastUserText);
    }
    return handleSend(lastUserText);
  }

  // ---------- Reset ----------
  function openResetConfirm() {
    if (!hasConversation() && !busyRef.current) {
      resetConversation();
      return 'reset';
    }
    setConfirmReset(true);
    return 'confirm';
  }

  function cancelResetConfirm() {
    setConfirmReset(false);
  }

  function resetConversation() {
    setConfirmReset(false);
    cancelActiveRun();
    clearRateCooldown();
    setBusy(false);
    setStreaming(false);
    setTyping(false);
    lastUserTextRef.current = '';
    setMessages([]);

    const old = sessionIdRef.current || loadSession();
    const nextId = createDistinctSessionId(old);
    sessionIdRef.current = nextId;
    saveSession(nextId);

    if (old && old !== nextId) {
      queuePendingReset(old);
      if (isOnline()) flushPendingResets().catch(() => {});
    }

    applyStatus(isOnline() ? 'ready' : 'offline');
    setInputValue('');
    announce(COPY.announceCleared);
  }

  function getStateSnapshot() {
    return {
      status: statusRef.current,
      messages: messagesRef.current
        .filter(
          (message) =>
            message.role === 'user' ||
            message.role === 'assistant' ||
            message.role === 'system',
        )
        .map((message) => ({
          id: message.id,
          role: message.role,
          text: message.text,
          sourcesFound: message.sourcesFound,
          incompleteLabel: message.incompleteLabel,
        })),
      sessionId: sessionIdRef.current,
      busy: busyRef.current,
      streaming: streamingRef.current,
      confirmReset: confirmResetRef.current,
      lastUserText: lastUserTextRef.current,
    };
  }

  // ---------- Lifecycle ----------
  useEffect(() => {
    mountedRef.current = true;
    sessionIdRef.current = loadSession();

    const handleOnline = () => {
      if (statusRef.current === 'offline') startHealthCheck();
      flushPendingResets().catch(() => {});
    };
    const handleOffline = () => {
      applyStatus('offline');
    };

    window.addEventListener('online', handleOnline);
    window.addEventListener('offline', handleOffline);

    if (isOnline()) flushPendingResets().catch(() => {});

    let idleId = null;
    let fallbackTimer = null;
    const runInitialHealth = () => {
      if (mountedRef.current) checkHealth();
    };
    if (
      typeof window !== 'undefined' &&
      'requestIdleCallback' in window &&
      typeof window.requestIdleCallback === 'function'
    ) {
      idleId = window.requestIdleCallback(runInitialHealth, { timeout: 1500 });
    } else {
      fallbackTimer = setTimeout(runInitialHealth, 800);
    }

    return () => {
      mountedRef.current = false;
      requestGenerationRef.current += 1;
      healthSeqRef.current += 1;

      window.removeEventListener('online', handleOnline);
      window.removeEventListener('offline', handleOffline);

      if (
        idleId !== null &&
        typeof window.cancelIdleCallback === 'function'
      ) {
        window.cancelIdleCallback(idleId);
      }
      if (fallbackTimer) clearTimeout(fallbackTimer);
      clearHealthTimer();
      if (healthControllerRef.current) {
        try {
          healthControllerRef.current.abort(new Error('unmounted'));
        } catch {
          // ignore
        }
        healthControllerRef.current = null;
      }
      healthInFlightRef.current = false;
      clearRateCooldown({ updateState: false });
      if (resetFlushTimerRef.current) {
        clearTimeout(resetFlushTimerRef.current);
        resetFlushTimerRef.current = null;
      }
      if (announceTimerRef.current) {
        clearTimeout(announceTimerRef.current);
        announceTimerRef.current = null;
      }
      const active = activeRunRef.current;
      activeRunRef.current = null;
      if (active) {
        try {
          active.clearTimers();
        } catch {
          // ignore
        }
        try {
          active.controller.abort(new Error('unmounted'));
        } catch {
          // ignore
        }
      }
    };
    // Mount-only lifecycle; all dynamic values are read through refs.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // ---------- Derived view state ----------
  let stripText = '';
  let stripShowRetry = false;
  let stripIsError = false;
  if (status === 'connecting') {
    stripText = COPY.stripConnecting;
  } else if (status === 'waking') {
    stripText = COPY.stripWaking;
    stripShowRetry = true;
  } else if (status === 'offline') {
    stripText = COPY.stripOffline;
    stripIsError = true;
  } else if (status === 'unreachable') {
    stripText = COPY.stripUnreachable;
    stripShowRetry = true;
    stripIsError = true;
  } else if (status === 'unavailable') {
    stripText = COPY.stripUnavailable;
    stripShowRetry = true;
    stripIsError = true;
  } else if (status === 'error') {
    stripText = COPY.stripError;
    stripShowRetry = true;
    stripIsError = true;
  } else if (status === 'rate_limited') {
    stripText =
      cooldown > 0 ? `${COPY.stripRate} (${cooldown}s)` : COPY.stripRate;
    stripIsError = true;
  }

  const blocking = isBlockingStatus(status);
  const canSend =
    (status === 'ready' || status === 'error') && !busy && !streaming;
  const inputDisabled = blocking;
  const sendDisabled = streaming ? false : !canSend || !inputValue.trim();
  const sendMode = streaming ? 'stop' : 'send';
  const resetDisabled = busy || streaming;
  const counterVisible = inputValue.length >= LIMITS.counterThreshold;
  const counterText = counterVisible
    ? `${inputValue.length}/${LIMITS.maxMessage}`
    : '';

  return {
    status,
    headerStatusText: STATUS_DISPLAY[status] || COPY.connecting,
    headerDotStatus: statusDotState(status),
    strip: {
      text: stripText,
      showRetry: stripShowRetry,
      isError: stripIsError,
    },
    messages,
    typing,
    busy,
    streaming,
    inputValue,
    setInputValue,
    confirmReset,
    announcement,
    isBlocking: blocking,
    inputDisabled,
    sendDisabled,
    sendMode,
    resetDisabled,
    counterVisible,
    counterText,
    handleSend,
    stopStreaming,
    retryLast,
    openResetConfirm,
    cancelResetConfirm,
    resetConversation,
    startHealthCheck,
    ensureHealthOnOpen,
    handleVisibilityVisible,
    hasConversation,
    getStateSnapshot,
  };
}
