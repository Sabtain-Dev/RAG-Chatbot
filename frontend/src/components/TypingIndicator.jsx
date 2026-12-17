import logoUrl from '../assets/lumeluxe-chatbot-logo.jpeg';
import { COPY } from '../config/chatConfig.js';

export default function TypingIndicator() {
  return (
    <div className="ll-msg ll-msg--bot" id="ll-typing-row">
      <div className="ll-msg__avatar" aria-hidden="true">
        <img src={logoUrl} alt="" width="24" height="24" />
      </div>
      <div className="ll-msg__bubble">
        <div
          className="ll-typing"
          aria-label="Assistant is checking the store information"
        >
          <span className="ll-typing__dot" aria-hidden="true" />
          <span className="ll-typing__dot" aria-hidden="true" />
          <span className="ll-typing__dot" aria-hidden="true" />
          <span className="ll-typing-label">{COPY.thinking}</span>
        </div>
      </div>
    </div>
  );
}
