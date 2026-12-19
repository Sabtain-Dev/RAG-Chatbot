# RAG Chatbot: Architecture

## Overview
Production-oriented RAG chatbot for LumeLuxe e-commerce customer support.
It runs as a standalone React (Vite) chat frontend plus a containerized FastAPI
backend. Stage 4 migrated and refined the standalone widget; integration into
the native React storefront and retirement of the standalone deployment remain
Stage 5 work and require separate approval.

## Architecture

```text
User
  |
  v
Standalone Chat Frontend (Vercel, React + Vite static build)
  |
 HTTPS (exact CORS allowlist, no credentials)
  v
FastAPI Backend (Docker / SnapDeploy)
  |
  +------------------+------------------+
  |                  |                  |
  v                  v                  v
ChromaDB          Groq API        MongoDB Atlas
Vector Store       LLM            Live Product Catalog
```

## Components
- Frontend: accessible standalone React 19 + Vite chat widget in `frontend/`
  (streaming, stop/retry, offline reset queue, dynamic viewport, scroll
  locking). It is split into components (presentation/interaction), hooks
  (`useChatEngine` conversation state machine, media query, scroll lock),
  services (`chatApi` SSE/fetch transport, `sessionStorage` id + pending-reset
  queue) and utils (safe Markdown renderer), with styles scoped under
  `.ll-chat-root`. API base configuration resolves `VITE_CHAT_API_URL` ->
  `window.LUMELUXE_CHAT_API_URL` -> `/api` same-origin Vite dev proxy in
  development -> the deployed backend URL; see `frontend/README.md`.
  In development Vite proxies `/api/*` to `http://127.0.0.1:8000` (stripping
  `/api`, target overridable server-side with `CHAT_API_PROXY_TARGET`). This
  keeps the backend loopback-only and CORS unchanged, and lets a phone on the
  same Wi-Fi use `npm run dev:lan` with `http://<computer-lan-ip>:5173/`
  without hardcoding any LAN IP.
- Backend endpoints: `POST /chat`, `POST /chat/stream` (SSE), `POST /chat/reset`,
  `GET /health`, `GET /metrics`.
- Retrieval: `BAAI/bge-small-en-v1.5` through FastEmbed/ONNX and ChromaDB.
  Retrieval uses bounded context and one bounded broader retry when initial
  retrieval is empty; empty or interrupted streams are handled explicitly.
- LLM: Groq API using `openai/gpt-oss-20b`.
- Product authority: MongoDB Atlas `Lume_Luxe.sellerproducts` (active products)
  is authoritative for current price, original price, discount, and stock.
  The knowledge base is authoritative for descriptions, benefits, categories
  and education. Stale KB price/stock signals are omitted from prompts and
  ignored when they conflict with live MongoDB data. If live MongoDB cannot be
  verified, the assistant says so instead of quoting stale values.
- Knowledge base: cleaned text in `data/cleaned` indexed into `chroma_db`.
- Memory: in-process, in-RAM only. Bounded to 6 messages per session, 500
  sessions (LRU eviction) and 30 minutes idle expiry. `POST /chat/reset` clears
  one session; a server restart clears everything. No conversation transcripts
  are written to disk or logs.
- Protection: exact CORS allowlist, strict request validation, per-IP rate
  limiting (15/min chat and chat/stream, 10/min reset), outbound LLM throttle,
  friendly non-leaking errors, and content-free operational metrics.

## RAG Flow

```text
User Question + bounded session history
     |
     v
FastAPI /chat or /chat/stream
     |
     v
Load live MongoDB catalogue + resolve product/context
     |
     +--> structured live facts (price, stock, comparison, fallback)
     |
     v
Retrieve relevant KB documents (bounded context + one broader retry)
     |
     v
Grounded prompt (live catalogue authoritative over stale KB values)
     |
     v
Groq LLM
     |
     v
Grounded / streamed answer, honest limitation or fallback
```

## Grounding Rule
The chatbot must not fabricate unavailable information. Current price and stock
come only from live MongoDB; descriptions and policy facts come from the KB.
If the knowledge base or live catalogue cannot support an answer, the assistant
states the limitation and offers rephrasing or the approved LumeLuxe contact
route (WhatsApp/phone). `sources_found` is only true when the answer is
genuinely supported; unavailable answers drop the sourced flag.

## Knowledge Base Maintenance
`scripts/kb_maintenance.py` provides a staged, approval-gated workflow:
`stage` -> `validate` -> `index-staged` -> `verify-staged`, then human-approved
`apply` / `rollback`. Staging and isolated indexing never modify live
`data/cleaned` or `chroma_db`. Duplicate legacy product files and mojibake are
handled at stage time; commercial price/stock lines are stripped so MongoDB
remains the runtime authority. Backups stay outside the repository. Do not
commit `chroma_db` runtime artifacts as part of a content update.

## Security and Privacy
- Secrets are supplied through environment variables; no credentials are
  committed or exposed to the public frontend.
- Only required MongoDB product data is ingested; customer PII is not ingested.
- CORS allows only `https://lumeluxe.vercel.app` and `http://localhost:5173`
  for development, with GET/POST methods, `Accept`/`Content-Type` headers and
  `allow_credentials=False`. Preview/wildcard/`lumeluxe.pk` origins are rejected.
- Chat inputs are length/character/session-ID validated; extra fields are
  rejected; validation and server errors are friendly and contain no internals.
- Request logging records only route/method/status/duration and exception type
  where needed; it never logs message bodies, prompts, answers, session IDs, IPs
  or query strings. `/metrics` exposes aggregate operational counters only
  (requests, latency, 5xx, 429, LLM failures, empty/interrupted streams) and no
  conversation content or per-user behaviour analytics.
- Frontend browser storage holds only a random session ID and old session IDs
  queued for reset while offline, never message text.

## Deployment
Backend is containerized (`Dockerfile`) and deployed on SnapDeploy; the
standalone React frontend is built with `npm run build` (`frontend/dist/`) and
deployed as a static site on Vercel (`https://lumeluxe-chatbot.vercel.app`).
The storefront is `https://lumeluxe.vercel.app`. Free-tier SnapDeploy may wake
with HTTP 503 while starting.

## Not Yet Implemented (separate approval)
- Native React storefront widget integration and retirement of the standalone
  deployment (Stage 5). Stage 4 exposes documented entry points only
  (`frontend/src/index.js`: `ChatWidget`, `resolveApiBase`, `useChatEngine`;
  plus `styles/chat.css`) and changes no storefront files.
- Persistent always-on hosting / paid keep-warm.
- New analytics or CRM integrations.
