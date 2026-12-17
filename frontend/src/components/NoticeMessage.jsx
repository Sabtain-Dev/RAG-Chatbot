export default function NoticeMessage({ message, onRetry }) {
  return (
    <div className="ll-notice">
      <p>{message.text}</p>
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
