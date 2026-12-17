import { useCallback, useEffect, useRef, useState } from 'react';
import { LIMITS } from '../config/chatConfig.js';
import { useChatEngine } from '../hooks/useChatEngine.js';
import { useMediaQuery } from '../hooks/useMediaQuery.js';
import { useBodyScrollLock } from '../hooks/useBodyScrollLock.js';
import ChatLauncher from './ChatLauncher.jsx';
import ChatHeader from './ChatHeader.jsx';
import StatusStrip from './StatusStrip.jsx';
import MessageList from './MessageList.jsx';
import ChatComposer from './ChatComposer.jsx';

/**
 * Standalone LumeLuxe Assistant widget.
 *
 * UI shell responsibilities: open/close, desktop-docked vs mobile modal sheet,
 * focus management, focus trap (mobile), body scroll lock (mobile), dynamic
 * visual viewport sizing, auto-scroll / new-message pill, outside click and
 * Escape handling. Conversation/API/session logic is in useChatEngine.
 */
export function ChatWidget({ apiBase, fetchImpl } = {}) {
  const engine = useChatEngine({ apiBase, fetchImpl });
  const [open, setOpen] = useState(false);
  const [showNewPill, setShowNewPill] = useState(false);
  const isMobileSheet = useMediaQuery(LIMITS.mobileBreakpointQuery);

  const launcherRef = useRef(null);
  const panelRef = useRef(null);
  const closeBtnRef = useRef(null);
  const inputRef = useRef(null);
  const messagesRef = useRef(null);
  const confirmYesRef = useRef(null);

  const openRef = useRef(open);
  const isMobileRef = useRef(isMobileSheet);
  const followScrollRef = useRef(true);
  const wasOpenRef = useRef(false);
  const scrollTrackingRef = useRef({
    count: 0,
    lastId: null,
    lastText: null,
    hadTyping: false,
  });
  const latestRef = useRef({});

  openRef.current = open;
  isMobileRef.current = isMobileSheet;

  const scrollToBottom = useCallback((force = false) => {
    const el = messagesRef.current;
    if (!el) return;
    const distance = el.scrollHeight - el.scrollTop - el.clientHeight;
    if (force || distance < LIMITS.newMessageThresholdPx) {
      el.scrollTop = el.scrollHeight;
      followScrollRef.current = true;
      setShowNewPill(false);
    }
  }, []);

  useBodyScrollLock(open && isMobileSheet);

  // ---------- Actions ----------
  const openPanel = () => {
    setOpen(true);
    engine.ensureHealthOnOpen();
  };

  const closePanel = () => {
    setOpen(false);
    setShowNewPill(false);
    engine.cancelResetConfirm();
  };

  const restoreFocus = (inPanel) => {
    requestAnimationFrame(() => {
      let target;
      if (inPanel) {
        const input = inputRef.current;
        target =
          !isMobileRef.current && input && !input.disabled
            ? input
            : closeBtnRef.current;
      } else {
        target = launcherRef.current;
      }
      if (target) target.focus({ preventScroll: true });
    });
  };

  const handleResetClick = () => {
    const result = engine.openResetConfirm();
    if (result === 'reset' && !isMobileRef.current) {
      requestAnimationFrame(() => {
        const input = inputRef.current;
        if (input && !input.disabled) {
          input.focus({ preventScroll: true });
        }
      });
    }
  };

  const handleConfirmReset = () => {
    engine.resetConversation();
    if (!isMobileRef.current) {
      requestAnimationFrame(() => {
        const input = inputRef.current;
        if (input && !input.disabled) {
          input.focus({ preventScroll: true });
        }
      });
    }
  };

  const handleCancelReset = () => {
    engine.cancelResetConfirm();
    restoreFocus(true);
  };

  const handleSubmit = (event) => {
    event.preventDefault();
    if (engine.streaming) {
      engine.stopStreaming();
      return;
    }
    engine.handleSend();
  };

  const handlePrompt = (text) => {
    if (!text || engine.isBlocking) return;
    engine.handleSend(text);
  };

  const handleNewPillClick = () => {
    scrollToBottom(true);
    if (inputRef.current) {
      inputRef.current.focus({ preventScroll: true });
    }
  };

  const handleMessagesScroll = () => {
    const el = messagesRef.current;
    if (!el) return;
    const nearBottom =
      el.scrollHeight - el.scrollTop - el.clientHeight <
      LIMITS.newMessageThresholdPx;
    followScrollRef.current = nearBottom;
    if (nearBottom) {
      setShowNewPill(false);
    } else if (engine.streaming) {
      setShowNewPill(true);
    }
  };

  latestRef.current = {
    open,
    isMobileSheet,
    openPanel,
    closePanel,
    restoreFocus,
    engine,
  };

  // ---------- Focus on open / close ----------
  useEffect(() => {
    if (open) {
      wasOpenRef.current = true;
      const moveFocus = () => {
        if (!panelRef.current) return;
        const target = isMobileRef.current
          ? closeBtnRef.current
          : inputRef.current;
        if (target) target.focus({ preventScroll: true });
      };
      const raf = requestAnimationFrame(moveFocus);
      const timer = setTimeout(moveFocus, 40);
      return () => {
        cancelAnimationFrame(raf);
        clearTimeout(timer);
      };
    }

    if (wasOpenRef.current) {
      wasOpenRef.current = false;
      const launcher = launcherRef.current;
      if (launcher) launcher.focus({ preventScroll: true });
    }
    return undefined;
  }, [open]);

  // ---------- Reset confirmation focus ----------
  useEffect(() => {
    if (engine.confirmReset && confirmYesRef.current) {
      confirmYesRef.current.focus({ preventScroll: true });
    }
  }, [engine.confirmReset]);

  // ---------- Auto-scroll + new message pill ----------
  useEffect(() => {
    const el = messagesRef.current;
    if (!el) return;

    const previous = scrollTrackingRef.current;
    const lastMessage = engine.messages[engine.messages.length - 1];
    const lastId = lastMessage ? lastMessage.id : null;
    const lastText =
      lastMessage && lastMessage.role === 'assistant'
        ? lastMessage.text
        : null;

    if (engine.messages.length === 0 && previous.count > 0) {
      el.scrollTop = 0;
      followScrollRef.current = true;
      setShowNewPill(false);
    } else if (engine.typing && !previous.hadTyping) {
      scrollToBottom(true);
    } else if (engine.messages.length > previous.count) {
      scrollToBottom(true);
    } else if (lastId && lastId === previous.lastId && lastText !== previous.lastText) {
      scrollToBottom(false);
    }

    scrollTrackingRef.current = {
      count: engine.messages.length,
      lastId,
      lastText,
      hadTyping: engine.typing,
    };
  }, [engine.messages, engine.typing, scrollToBottom]);

  // ---------- Keyboard: Escape + mobile focus trap ----------
  useEffect(() => {
    const handleKeyDown = (event) => {
      const current = latestRef.current;
      if (!current.open) return;

      if (event.key === 'Escape') {
        if (current.engine.confirmReset) {
          event.preventDefault();
          current.engine.cancelResetConfirm();
          current.restoreFocus(true);
          return;
        }
        event.preventDefault();
        current.closePanel();
        return;
      }

      // Desktop panel is non-modal; focus trap applies only to the mobile sheet.
      if (event.key !== 'Tab' || !current.isMobileSheet) return;
      const panel = panelRef.current;
      if (!panel) return;
      const items = Array.from(
        panel.querySelectorAll(
          'button:not([disabled]):not([hidden]), [href], input:not([disabled]), [tabindex]:not([tabindex="-1"])',
        ),
      ).filter(
        (element) =>
          element.offsetParent !== null || element.getClientRects().length > 0,
      );
      if (!items.length) return;
      const first = items[0];
      const last = items[items.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener('keydown', handleKeyDown);
    return () => document.removeEventListener('keydown', handleKeyDown);
  }, []);

  // ---------- Desktop outside click ----------
  useEffect(() => {
    const handlePointerDown = (event) => {
      const current = latestRef.current;
      if (!current.open || current.isMobileSheet) return;
      const panel = panelRef.current;
      const launcher = launcherRef.current;
      if (
        (panel && panel.contains(event.target)) ||
        (launcher && launcher.contains(event.target))
      ) {
        return;
      }
      current.closePanel();
    };
    document.addEventListener('pointerdown', handlePointerDown);
    return () => document.removeEventListener('pointerdown', handlePointerDown);
  }, []);

  // ---------- Visibility recheck / pending reset flush ----------
  useEffect(() => {
    const handleVisibility = () => {
      if (document.visibilityState === 'visible') {
        const current = latestRef.current;
        current.engine.handleVisibilityVisible(current.open);
      }
    };
    document.addEventListener('visibilitychange', handleVisibility);
    return () => document.removeEventListener('visibilitychange', handleVisibility);
  }, []);

  // ---------- Dynamic visual viewport (mobile sheet) ----------
  useEffect(() => {
    const panel = panelRef.current;
    if (!panel) return undefined;

    const applyViewport = () => {
      if (!isMobileSheet || !open) {
        panel.style.removeProperty('--ll-vv-height');
        panel.style.removeProperty('--ll-vv-top');
        return;
      }
      const vv = window.visualViewport;
      if (vv) {
        panel.style.setProperty(
          '--ll-vv-height',
          Math.max(240, Math.round(vv.height)) + 'px',
        );
        panel.style.setProperty('--ll-vv-top', Math.round(vv.offsetTop) + 'px');
      } else {
        panel.style.removeProperty('--ll-vv-height');
        panel.style.removeProperty('--ll-vv-top');
      }
      if (followScrollRef.current) {
        requestAnimationFrame(() => {
          // On an empty conversation the welcome content must stay at the top,
          // even when a viewport resize (keyboard/orientation) shrinks the sheet.
          if (latestRef.current.engine.messages.length === 0) {
            if (messagesRef.current) messagesRef.current.scrollTop = 0;
          } else {
            scrollToBottom(true);
          }
        });
      }
    };

    applyViewport();
    window.addEventListener('resize', applyViewport);
    window.addEventListener('orientationchange', applyViewport);
    const vv = window.visualViewport;
    if (vv) {
      vv.addEventListener('resize', applyViewport);
      vv.addEventListener('scroll', applyViewport);
    }
    return () => {
      window.removeEventListener('resize', applyViewport);
      window.removeEventListener('orientationchange', applyViewport);
      if (vv) {
        vv.removeEventListener('resize', applyViewport);
        vv.removeEventListener('scroll', applyViewport);
      }
    };
  }, [open, isMobileSheet, scrollToBottom]);

  // ---------- Manual QA hook (no secrets / no content logs) ----------
  useEffect(() => {
    const hook = {
      open: () => latestRef.current.openPanel(),
      close: () => latestRef.current.closePanel(),
      reset: () => latestRef.current.engine.resetConversation(),
      send: (text) => latestRef.current.engine.handleSend(text),
      get state() {
        const current = latestRef.current;
        return { ...current.engine.getStateSnapshot(), open: current.open };
      },
    };
    window.__LumeLuxeChat = hook;
    return () => {
      if (window.__LumeLuxeChat === hook) delete window.__LumeLuxeChat;
    };
  }, []);

  const showWelcome = !engine.messages.some(
    (message) =>
      message.role === 'user' ||
      message.role === 'assistant' ||
      message.role === 'system',
  );

  return (
    <div id="ll-chat-root" className="ll-chat-root">
      <ChatLauncher
        open={open}
        hidden={open && isMobileSheet}
        launcherRef={launcherRef}
        onToggle={() => (open ? closePanel() : openPanel())}
      />

      <section
        id="ll-chat-panel"
        ref={panelRef}
        className={'ll-chat-panel' + (open ? ' is-open' : '')}
        role="dialog"
        aria-modal={open && isMobileSheet ? 'true' : 'false'}
        aria-labelledby="ll-chat-title"
        aria-hidden={open ? 'false' : 'true'}
        inert={open ? undefined : true}
        aria-busy={engine.busy ? 'true' : 'false'}
      >
        <ChatHeader
          statusText={engine.headerStatusText}
          statusDot={engine.headerDotStatus}
          resetDisabled={engine.resetDisabled}
          onReset={handleResetClick}
          onClose={closePanel}
          closeBtnRef={closeBtnRef}
        />

        <StatusStrip strip={engine.strip} onRetry={engine.startHealthCheck} />

        <MessageList
          containerRef={messagesRef}
          showWelcome={showWelcome}
          promptDisabled={engine.isBlocking}
          onPrompt={handlePrompt}
          messages={engine.messages}
          typing={engine.typing}
          showNewPill={showNewPill}
          onNewPillClick={handleNewPillClick}
          onScroll={handleMessagesScroll}
          onRetry={engine.retryLast}
        />

        <p
          id="ll-chat-sr-status"
          className="ll-sr-only"
          role="status"
          aria-live="polite"
          aria-atomic="true"
        >
          {engine.announcement}
        </p>

        <ChatComposer
          inputRef={inputRef}
          inputValue={engine.inputValue}
          onInputChange={engine.setInputValue}
          inputDisabled={engine.inputDisabled}
          sendDisabled={engine.sendDisabled}
          sendMode={engine.sendMode}
          counterVisible={engine.counterVisible}
          counterText={engine.counterText}
          onSubmit={handleSubmit}
          confirmReset={engine.confirmReset}
          onCancelReset={handleCancelReset}
          onConfirmReset={handleConfirmReset}
          confirmYesRef={confirmYesRef}
        />
      </section>
    </div>
  );
}

export default ChatWidget;
