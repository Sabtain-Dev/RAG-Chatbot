import { COPY, LIMITS } from '../config/chatConfig.js';
import { SendIcon, StopIcon } from './icons.jsx';
import ResetConfirm from './ResetConfirm.jsx';
import ChatFooter from './ChatFooter.jsx';

export default function ChatComposer({
  inputRef,
  inputValue,
  onInputChange,
  inputDisabled,
  sendDisabled,
  sendMode,
  counterVisible,
  counterText,
  onSubmit,
  confirmReset,
  onCancelReset,
  onConfirmReset,
  confirmYesRef,
}) {
  return (
    <div className="ll-chat-composer-wrap">
      <ResetConfirm
        visible={confirmReset}
        onCancel={onCancelReset}
        onConfirm={onConfirmReset}
        confirmYesRef={confirmYesRef}
      />
      <form
        id="ll-chat-form"
        className="ll-chat-composer"
        noValidate
        onSubmit={onSubmit}
      >
        <label className="ll-sr-only" htmlFor="ll-chat-input">
          Message LumeLuxe Assistant
        </label>
        <div
          className={
            'll-chat-input-shell' + (counterVisible ? ' has-counter' : '')
          }
        >
          <input
            id="ll-chat-input"
            ref={inputRef}
            className="ll-chat-input"
            type="text"
            name="message"
            placeholder={COPY.inputPlaceholder}
            maxLength={LIMITS.maxMessage}
            autoComplete="off"
            autoCapitalize="sentences"
            enterKeyHint="send"
            value={inputValue}
            disabled={inputDisabled}
            onChange={(event) => onInputChange(event.target.value)}
          />
          <span
            id="ll-chat-counter"
            className={
              'll-chat-counter' + (counterVisible ? ' is-visible' : '')
            }
            aria-live="off"
          >
            {counterText}
          </span>
        </div>
        <button
          id="ll-chat-send"
          className="ll-chat-send"
          type="submit"
          aria-label={sendMode === 'stop' ? 'Stop response' : 'Send message'}
          data-mode={sendMode}
          disabled={sendDisabled}
        >
          <SendIcon />
          <StopIcon />
        </button>
      </form>
      <ChatFooter />
    </div>
  );
}
