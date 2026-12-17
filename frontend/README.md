# LumeLuxe Assistant — Standalone React Frontend

Stage 4 standalone chat widget for LumeLuxe, migrated from the legacy
HTML/CSS/vanilla-JS widget to React 19 + Vite. It keeps the existing FastAPI
contract (`GET /health`, `POST /chat/stream`, `POST /chat/reset`) and all
legacy behaviour (streaming, Stop, Retry, session persistence, offline reset
queue, waking/offline/rate-limit states, WhatsApp fallback, keyboard and
focus handling).

This directory is the standalone review app. It is **not** wired into the
main storefront; native storefront integration and retirement of the
standalone deployment remain Stage 5 decisions for owner approval.

## Quick start (local development)

Prerequisites: Node.js + npm, Python `.venv` at the repository root, backend
running on `http://127.0.0.1:8000`.

```powershell
# terminal 1 — backend (repository root)
cd E:\git\RAG-Chatbot
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000

# terminal 2 — frontend
cd E:\git\RAG-Chatbot\frontend
npm install
npm run dev
```

Open `http://localhost:5173` (use `localhost`, not `127.0.0.1`: the backend
CORS allowlist contains only `http://localhost:5173` and
`https://lumeluxe.vercel.app`). Vite runs with `strictPort: true`; port 5173
must be free.

| Script | Purpose |
| --- | --- |
| `npm run dev` | Vite dev server on `http://localhost:5173` |
| `npm run build` | Production build to `dist/` |
| `npm run preview` | Serve the production build on `http://localhost:5173` |
| `npm test` | Vitest + jsdom + React Testing Library + axe-core (mocked transport) |
| `npm run test:watch` | Vitest watch mode |
| `npm run test:integration` | Vitest run of `tests/integration` (when present) |

## API base configuration

`src/config/api.js` resolves the API base in this order:

1. `VITE_CHAT_API_URL` — build-time env var (copy `.env.example` to `.env`).
2. `window.LUMELUXE_CHAT_API_URL` — optional runtime override for embedding
   or QA harnesses.
3. `http://localhost:8000` when the page host is `localhost` / `127.0.0.1`.
4. `https://lumeluxe-chatbot-6fe84.containers.snapdeploy.app` otherwise.

Configuration is public only (`VITE_*` values are exposed to the browser).
Never put API keys or database credentials in any `VITE_*` variable. No
backend URLs, CORS settings, rate limits, retention rules or production
environment variables were changed for this frontend.

## Project structure

```text
frontend/
├── index.html                  # Vite HTML entry (viewport-fit=cover)
├── vite.config.js              # React plugin + Vitest jsdom config, port 5173
├── .env.example                # Public API base example (VITE_CHAT_API_URL)
├── public/                     # Static logo asset served at /lumeluxe-chatbot-logo.jpeg
└── src/
    ├── main.jsx                # Browser entry: mounts App with styles
    ├── App.jsx                 # DemoPage host + <ChatWidget />
    ├── index.js                # Stage 5 integration entry points (exports)
    ├── config/
    │   ├── api.js              # API base resolution
    │   └── chatConfig.js       # Limits, copy, storage keys, links
    ├── services/
    │   ├── chatApi.js          # fetch/SSE transport for the 3 backend endpoints
    │   └── sessionStorage.js   # session id + offline pending-reset queue
    ├── hooks/
    │   ├── useChatEngine.js    # Conversation state machine / health / stream / reset queue
    │   ├── useMediaQuery.js    # Mobile-sheet / pointer breakpoint
    │   └── useBodyScrollLock.js# Background scroll lock while mobile sheet is open
    ├── components/
    │   ├── ChatWidget.jsx      # Shell: open/close, focus, scroll, viewport, QA hook
    │   ├── ChatLauncher.jsx, ChatHeader.jsx, StatusStrip.jsx,
    │   ├── Welcome.jsx, MessageList.jsx, MessageBubble.jsx,
    │   ├── NoticeMessage.jsx, TypingIndicator.jsx, ChatComposer.jsx,
    │   ├── ResetConfirm.jsx, ChatFooter.jsx, DemoPage.jsx, icons.jsx
    ├── utils/
    │   └── markdown.jsx        # Safe React Markdown renderer (no raw HTML)
    ├── styles/
    │   ├── tokens.css          # LumeLuxe palette, type, motion tokens
    │   ├── base.css            # Standalone demo page styles
    │   └── chat.css            # Scoped (.ll-chat-root) widget styles + responsive/AA
    └── test/ + *.test.jsx      # Unit/component/a11y tests (mocked transport)
```

### Separation of concerns

- **Services** (`src/services/`) own transport and browser storage only; no
  React imports. `chatApi.js` parses SSE frames (`meta`, `token`, `done`,
  `error`), enforces timeouts, and maps HTTP 429/503/5xx/network failures to
  friendly codes without exposing internals.
- **Hook** (`useChatEngine.js`) owns conversation state, streaming lifecycle,
  Stop/abort, fresh Retry, health polling with backoff, offline reset queue
  and session-id rotation. Request generations invalidate stale responses
  (including reset-while-streaming).
- **Components** are presentation + interaction only. `ChatWidget` composes
  them and handles focus trap/restoration, Escape/outside click,
  `visualViewport` sizing, auto-scroll and the "New message" pill.
- **Styles** are scoped under `.ll-chat-root` (with `:where()` zero-specificity
  resets) so they cannot leak into a future host storefront.

### QA hook

In dev/test builds `window.__LumeLuxeChat` exposes a read-only state snapshot
and `state` for the Stage 4 QA scripts (`doc-agent/Lumeluxe-Audit/qa/stage-4/`).
It is not required by the UI.

## Behaviour preserved from the legacy widget

- `GET /health` on load/open, retries with backoff, 503 "waking up" state.
- `POST /chat/stream` SSE streaming with typed indicator, Stop preserving the
  partial answer and marking it incomplete, Retry sending a fresh request
  without duplicating the user message, empty-stream prevention, duplicate
  submission prevention.
- `POST /chat/reset` on confirmed Start Over; while offline, old session IDs
  are queued in `lumeluxe_chat_pending_resets` and flushed on reconnect; new
  session IDs never reuse old ones.
- Session id in `lumeluxe_chat_session_id`; messages are not persisted.
- Exact WhatsApp fallback link and privacy link, both `target="_blank"` with
  `rel="noopener noreferrer"`.
- Friendly error copy only; no backend internals, stack traces or raw response
  text reach the UI.
- Plain-text answers with safe Markdown rendering (tables wrapped in a
  scrollable region, links validated, no `dangerouslySetInnerHTML`). Product
  cards were not part of the baseline and remain not applicable.

## Accessibility and responsive behaviour

- WCAG 2.2 AA target: labelled launcher/dialog/input, `role="log"` polite live
  region, separate polite status announcer, visible focus rings, focus trap in
  the mobile modal sheet, Escape to close, focus restoration, 44px primary
  touch targets, reduced-motion support.
- Breakpoints: desktop docked panel (384×544) on wide screens; full-screen
  modal sheet at `(max-width: 639px), (max-height: 520px) and (pointer: coarse)`
  with background scroll lock and visual-viewport sizing for mobile keyboards.
- Stage 4 verification: `doc-agent/Lumeluxe-Audit/qa/stage-4/` and reports
  `STAGE-4-01` … `STAGE-4-10` in `doc-agent/Lumeluxe-Audit/`.

## Stage 5 readiness (not implemented)

`src/index.js` exports `ChatWidget`, `resolveApiBase` and `useChatEngine`.
A future storefront integration imports:

```jsx
import { ChatWidget } from './frontend/src/index.js';
import './frontend/src/styles/chat.css'; // also imports tokens.css
```

`chat.css` is self-contained: it imports `tokens.css` (the verified LumeLuxe
token set, `:root` variables plus layout/motion variables) and scopes all
resets and component rules under `.ll-chat-root`, so it does not reset host
buttons, inputs, paragraphs, images or links.

and renders `<ChatWidget />` once (optionally passing `apiBase` or
`fetchImpl`). CSS is scoped to `.ll-chat-root`. No storefront files, backend
files or production configuration were modified in Stage 4; integration is
deferred to Stage 5 with owner approval.
