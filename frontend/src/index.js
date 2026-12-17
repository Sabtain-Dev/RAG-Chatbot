/**
 * Stage 5 integration entry points (not yet integrated into the storefront).
 *
 * Import ChatWidget from this file (or directly from
 * ./components/ChatWidget.jsx) and import ./styles/chat.css. The widget is
 * standalone: it renders its own fixed launcher/panel and session state, and
 * accepts optional apiBase/fetchImpl props for host configuration/testing.
 */
export { default, ChatWidget } from './components/ChatWidget.jsx';
export { resolveApiBase } from './config/api.js';
export { useChatEngine } from './hooks/useChatEngine.js';
