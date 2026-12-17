import { PROMPTS } from '../config/chatConfig.js';
import { PromptArrowIcon, SparkleIcon } from './icons.jsx';

export default function Welcome({ disabled, onPrompt }) {
  return (
    <div id="ll-chat-welcome" className="ll-chat-welcome">
      <div className="ll-chat-welcome__icon" aria-hidden="true">
        <SparkleIcon />
      </div>
      <h2 className="ll-chat-welcome__title">How can I help you today?</h2>
      <p className="ll-chat-welcome__body">
        Ask about products, prices, delivery, or what suits your skin.
      </p>
      <div
        className="ll-chat-prompts"
        role="group"
        aria-label="Suggested questions"
      >
        {PROMPTS.map((prompt) => (
          <button
            key={prompt}
            type="button"
            className="ll-chat-prompt"
            data-prompt={prompt}
            disabled={disabled}
            onClick={() => onPrompt(prompt)}
          >
            <span className="ll-chat-prompt__text">{prompt}</span>
            <PromptArrowIcon />
          </button>
        ))}
      </div>
    </div>
  );
}
