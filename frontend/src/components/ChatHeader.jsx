import logoUrl from '../assets/lumeluxe-chatbot-logo.jpeg';
import { CloseIcon, ResetIcon } from './icons.jsx';

export default function ChatHeader({
  statusText,
  statusDot,
  resetDisabled,
  onReset,
  onClose,
  closeBtnRef,
}) {
  return (
    <header className="ll-chat-header">
      <div className="ll-chat-header__brand">
        <div className="ll-chat-header__avatar" aria-hidden="true">
          <img src={logoUrl} alt="" width="32" height="32" />
        </div>
        <div className="ll-chat-header__text">
          <p id="ll-chat-title" className="ll-chat-header__title">
            LumeLuxe Assistant
          </p>
          <p className="ll-chat-header__status">
            <span
              id="ll-chat-status-dot"
              className="ll-chat-status-dot"
              data-status={statusDot}
              aria-hidden="true"
            />
            <span id="ll-chat-status-text">{statusText}</span>
          </p>
        </div>
      </div>
      <div className="ll-chat-header__actions">
        <button
          id="ll-chat-reset"
          className="ll-chat-icon-btn"
          type="button"
          aria-label="Start a new conversation"
          title="Start a new conversation"
          disabled={resetDisabled}
          onClick={onReset}
        >
          <ResetIcon />
        </button>
        <button
          id="ll-chat-close"
          ref={closeBtnRef}
          className="ll-chat-icon-btn ll-chat-icon-btn--close"
          type="button"
          aria-label="Close chat assistant"
          title="Close"
          onClick={onClose}
        >
          <CloseIcon />
        </button>
      </div>
    </header>
  );
}
