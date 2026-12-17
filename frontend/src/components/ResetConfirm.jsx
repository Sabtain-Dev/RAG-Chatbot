import { COPY } from '../config/chatConfig.js';

export default function ResetConfirm({
  visible,
  onCancel,
  onConfirm,
  confirmYesRef,
}) {
  return (
    <div
      id="ll-chat-reset-confirm"
      className="ll-chat-confirm"
      role="group"
      aria-label="Start a new conversation confirmation"
      hidden={!visible}
    >
      <p className="ll-chat-confirm__text">{COPY.confirmReset}</p>
      <div className="ll-chat-confirm__actions">
        <button
          id="ll-chat-confirm-cancel"
          type="button"
          className="ll-chat-confirm__btn ll-chat-confirm__btn--ghost"
          onClick={onCancel}
        >
          Cancel
        </button>
        <button
          id="ll-chat-confirm-yes"
          ref={confirmYesRef}
          type="button"
          className="ll-chat-confirm__btn ll-chat-confirm__btn--primary"
          onClick={onConfirm}
        >
          Start over
        </button>
      </div>
    </div>
  );
}
