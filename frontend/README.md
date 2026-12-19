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
# terminal 1 — backend (repository root, loopback only)
cd E:\git\RAG-Chatbot
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000

# terminal 2 — frontend
cd E:\git\RAG-Chatbot\frontend
npm install
npm run dev
```

Open `http://localhost:5173`. Vite runs with `strictPort: true`; port 5173
must be free. In development the browser calls same-origin `/api/*`; Vite
proxies `/api` to `http://127.0.0.1:8000` (stripping `/api`), so no
`frontend/.env` values are required locally. The backend remains loopback-only
and the exact backend CORS allowlist (`http://localhost:5173` and
`https://lumeluxe.vercel.app`) is unchanged.

### Phone on the same Wi-Fi (development only)

Keep the backend bound to `127.0.0.1`. Start Vite with the LAN-binding script:

```powershell
cd E:\git\RAG-Chatbot\frontend
npm run dev:lan
```

Open `http://<computer-lan-ip>:5173/` on the phone (the LAN IPv4 is chosen by
the router and can change; nothing in source needs editing). The phone calls
same-origin `/api/*` on the Vite host, which proxies to the loopback backend.
Allow Node.js on **Private** networks if Windows Firewall prompts for the first
time; no router or firewall rule is changed automatically. To remove LAN
exposure, stop `dev:lan` and return to `npm run dev` (localhost only).

- Emulated mobile/LAN browser verification is automated; **physical phone
  validation is BLOCKED on this host** (no device attached) and must be checked
  by the owner on the actual phone.
- Direct browser access to `http://<computer-lan-ip>:8000` is not used and not
  recommended: it would expose the backend on the LAN and browser cross-origin
  calls from a LAN page origin would still be rejected by the unchanged CORS
  allowlist. The Vite proxy is the supported path. If direct LAN backend access
  is ever needed for non-browser diagnostics, the owner can deliberately bind
  uvicorn to `0.0.0.0` and allow TCP 8000 on Private networks in Windows
  Firewall; this is an explicit temporary action, not part of normal setup.

| Script | Purpose |
| --- | --- |
| `npm run dev` | Vite dev server on `http://localhost:5173` (proxies `/api` to loopback backend) |
| `npm run dev:lan` | Vite dev server on `0.0.0.0:5173` for phones on the same Wi-Fi (same `/api` proxy) |
| `npm run build` | Production build to `dist/` (defaults to deployed HTTPS backend) |
| `npm run preview` | Serve the production build on `http://localhost:5173` (preview proxy configured; a production build still defaults to the deployed backend unless built with an explicit override) |
| `npm test` | Vitest + jsdom + React Testing Library + axe-core (mocked transport; 61 tests / 6 files) |
| `npm run test:watch` | Vitest watch mode |
| `npm run test:integration` | Vitest run of `tests/integration` (when present) |

## API base configuration

`src/config/api.js` resolves the API base in this order:

1. `VITE_CHAT_API_URL` — optional public build-time env override.
2. `window.LUMELUXE_CHAT_API_URL` — optional runtime override for embedding
   or QA harnesses.
3. Development (`import.meta.env.DEV`): same-origin `/api` — served by the Vite
   proxy for both `localhost` and LAN/phone hosts, so no LAN IP is hardcoded.
4. Production build: `https://lumeluxe-chatbot-6fe84.containers.snapdeploy.app`
   (never localhost or a LAN address).

The proxy target can be changed without browser-visible config by setting the
Node-side shell variable `CHAT_API_PROXY_TARGET` (default
`http://127.0.0.1:8000`); it is never exposed to the browser.

Configuration is public only (`VITE_*` values are exposed to the browser).
Never put API keys or database credentials in any `VITE_*` variable. No
backend URLs, CORS settings, rate limits, retention rules or production
environment variables were changed for this frontend.

- **`/v1/models` 404 log note (development only):** periodic `GET /v1/models`
  lines in the local backend log come from the local OpenCode CLI harness
  (`opencode/latest/2.5.1/cli`) probing `127.0.0.1:8000/health` then
  `/v1/models` every 30 s — not from this widget or backend. Do not add a fake
  route or suppress 404s; see `STAGE-4-11-REMEDIATION-REPORT.md` and
  `qa/stage-4-remediation/logs/v1-models-requester-headers.log`.

## Project structure

```text
frontend/
├── index.html                  # Vite HTML entry (viewport-fit=cover)
├── vite.config.js              # React plugin + Vitest jsdom config, port 5173, /api dev/preview proxy
├── .env.example                # Optional public override; locally not required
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
and `state` for the QA scripts
(`doc-agent/Lumeluxe-Audit/qa/stage-4-remediation/scripts/`). It is not
required by the UI.

## Behaviour preserved from the legacy widget

- `GET /health` on load/open, with distinct states: `503` → Waking up with
  bounded backoff; `502`/`504` gateway/proxy failure (for example Vite proxy
  when the local backend is down) or network/timeout → unavailable (`Offline`
  header, retryable strip, never Online); other 4xx/5xx → unavailable with
  manual Retry and no retry loop; browser offline → Offline; `200` → Online.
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
- Stage 4 verification: baseline evidence in
  `doc-agent/Lumeluxe-Audit/qa/stage-4/`, remediation evidence in
  `doc-agent/Lumeluxe-Audit/qa/stage-4-remediation/`, reports
  `STAGE-4-01` … `STAGE-4-11` in `doc-agent/Lumeluxe-Audit/`.
- `npm run dev:lan` browser validation is Chromium mobile emulation over the
  computer's LAN IP, not a physical device; physical phone checks remain
  BLOCKED until the owner tests on a real phone.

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
