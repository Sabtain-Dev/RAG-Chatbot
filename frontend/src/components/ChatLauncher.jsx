import { LauncherOpenIcon, LauncherCloseIcon } from './icons.jsx';

export default function ChatLauncher({ open, hidden, launcherRef, onToggle }) {
  return (
    <button
      id="ll-chat-launcher"
      ref={launcherRef}
      className="ll-chat-launcher"
      type="button"
      aria-label={open ? 'Close chat assistant' : 'Open chat assistant'}
      aria-expanded={open}
      aria-controls="ll-chat-panel"
      hidden={hidden}
      onClick={onToggle}
    >
      <LauncherOpenIcon />
      <LauncherCloseIcon />
    </button>
  );
}
