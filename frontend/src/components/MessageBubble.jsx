import logoUrl from '../assets/lumeluxe-chatbot-logo.jpeg';
import { COPY } from '../config/chatConfig.js';
import MarkdownContent from '../utils/markdown.jsx';

export default function MessageBubble({ message }) {
  const roleClass =
    message.role === 'user'
      ? 'user'
      : message.role === 'system'
        ? 'system'
        : 'bot';

  return (
    <div className={`ll-msg ll-msg--${roleClass}`} data-id={message.id}>
      {message.role === 'assistant' ? (
        <div className="ll-msg__avatar" aria-hidden="true">
          <img src={logoUrl} alt="" width="24" height="24" />
        </div>
      ) : null}
      <div className="ll-msg__bubble">
        {message.role === 'assistant' ? (
          <>
            <div
              className="ll-msg__content"
              aria-hidden={message.streaming ? 'true' : undefined}
            >
              <MarkdownContent text={message.text || ''} />
              {message.incompleteLabel ? (
                <p className="ll-msg__error">{message.incompleteLabel}</p>
              ) : null}
            </div>
            {message.sourcesFound === true ? (
              <p className="ll-msg__source">{COPY.sourceNote}</p>
            ) : null}
          </>
        ) : message.role === 'system' ? (
          message.text || ''
        ) : (
          <p>{message.text || ''}</p>
        )}
      </div>
    </div>
  );
}
