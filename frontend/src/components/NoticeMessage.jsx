import MarkdownContent from '../utils/markdown.jsx';

export default function NoticeMessage({ message, onRetry }) {
  return (
    <div className="ll-notice">
      <MarkdownContent text={message.text || ''} />
      {message.retry ? (
        <div className="ll-notice__actions">
          <button type="button" className="ll-notice__btn" onClick={onRetry}>
            Retry
          </button>
        </div>
      ) : null}
    </div>
  );
}
