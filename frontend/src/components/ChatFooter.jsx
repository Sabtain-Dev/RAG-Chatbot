import { COPY, LINKS } from '../config/chatConfig.js';
import { WhatsAppIcon } from './icons.jsx';

export default function ChatFooter() {
  return (
    <div className="ll-chat-footer">
      <a
        className="ll-chat-whatsapp"
        href={LINKS.whatsapp}
        target="_blank"
        rel="noopener noreferrer"
        aria-label="Continue on WhatsApp"
      >
        <WhatsAppIcon />
        <span>Continue on WhatsApp</span>
      </a>
      <p className="ll-chat-disclaimer">
        {COPY.disclaimer}{' '}
        <a
          className="ll-chat-privacy__link"
          href={LINKS.privacy}
          target="_blank"
          rel="noopener noreferrer"
        >
          Privacy policy
        </a>
      </p>
      <p className="ll-chat-privacy">{COPY.retention}</p>
    </div>
  );
}
