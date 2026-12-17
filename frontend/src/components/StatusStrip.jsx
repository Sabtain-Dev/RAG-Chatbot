export default function StatusStrip({ strip, onRetry }) {
  return (
    <div
      id="ll-chat-status-strip"
      className="ll-chat-status-strip"
      role="status"
      aria-live="polite"
      aria-atomic="true"
      hidden={!strip.text}
    >
      <span
        className={
          'll-chat-status-strip__dot' + (strip.isError ? ' is-error' : '')
        }
        aria-hidden="true"
      />
      <p id="ll-chat-status-strip-text" className="ll-chat-status-strip__text">
        {strip.text}
      </p>
      <button
        id="ll-chat-retry"
        className="ll-chat-link-btn"
        type="button"
        hidden={!strip.showRetry}
        onClick={onRetry}
      >
        Retry
      </button>
    </div>
  );
}
