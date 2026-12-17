import Welcome from './Welcome.jsx';
import MessageBubble from './MessageBubble.jsx';
import NoticeMessage from './NoticeMessage.jsx';
import TypingIndicator from './TypingIndicator.jsx';
import { NewMessageArrowIcon } from './icons.jsx';

export default function MessageList({
  containerRef,
  showWelcome,
  promptDisabled,
  onPrompt,
  messages,
  typing,
  showNewPill,
  onNewPillClick,
  onScroll,
  onRetry,
}) {
  return (
    <div
      id="ll-chat-messages"
      ref={containerRef}
      className="ll-chat-messages"
      role="log"
      aria-label="Conversation"
      aria-live="polite"
      aria-relevant="additions"
      onScroll={onScroll}
    >
      {showWelcome ? (
        <Welcome disabled={promptDisabled} onPrompt={onPrompt} />
      ) : null}

      {messages.map((message) =>
        message.kind === 'notice' ? (
          <NoticeMessage key={message.id} message={message} onRetry={onRetry} />
        ) : (
          <MessageBubble key={message.id} message={message} />
        ),
      )}

      {typing ? <TypingIndicator /> : null}

      <button
        id="ll-chat-new"
        className={'ll-new-messages' + (showNewPill ? ' is-visible' : '')}
        type="button"
        hidden={!showNewPill}
        onClick={onNewPillClick}
      >
        <NewMessageArrowIcon />
        <span>New message</span>
      </button>
    </div>
  );
}
