# RAG Chatbot: Deployment Guide

## Deployment Model

```text
Vercel Frontend (standalone static site)
      |
     HTTPS (exact CORS allowlist, no credentials)
      v
SnapDeploy Backend (FastAPI container)
      |
      +--> ChromaDB (bundled)
      +--> Groq API
      +--> MongoDB Atlas (live catalogue authority)
```

## Environment Variables

```env
MONGO_URI=your_mongodb_connection_string
GROQ_API_KEY=your_groq_api_key
GROQ_MODEL=openai/gpt-oss-20b
MONGO_TIMEOUT_MS=6000
```

`MONGO_TIMEOUT_MS` is optional (default `6000`). Never commit `.env` or real
credentials; never expose `MONGO_URI` or `GROQ_API_KEY` in the frontend.

## Local Docker Test

```bash
docker build -t lumeluxe-chatbot .
docker run -p 8000:8000 --env-file .env lumeluxe-chatbot
```

## Health Check

```text
GET /health
```

Expected:

```json
{"status":"healthy"}
```

A free-tier SnapDeploy container may return HTTP 503 HTML
("Waking up your container...") while starting; the frontend handles this as
the waking state with bounded retries. The frontend reports other failures
distinctly: a `502`/`504` gateway response (for example Vite's dev proxy when
the local backend is not running), network failure or timeout is treated as
unavailable, browser offline as Offline, and other 4xx/5xx responses as
unavailable with a manual Retry (no retry loop). None of these ever display
"Online".

> **Development-only `/v1/models` noise:** while the local AI coding harness
> OpenCode CLI (`User-Agent: opencode/latest/2.5.1/cli`) runs on the same
> machine it probes `127.0.0.1:8000/health` and `/v1/models` every 30 seconds,
> producing benign backend 404 log lines for `/v1/models`. That request is not
> from the LumeLuxe frontend or backend. Do not add a fake `/v1/models` route or
> suppress 404 logging; see `STAGE-4-11` for the captured evidence.

## Chat Checks

```text
POST /chat       JSON  {"message": "...", "session_id": "optional"}
POST /chat/stream SSE   same request body
POST /chat/reset  JSON  {"session_id": "..."}
```

Example:

```json
{
  "message": "What is the current price of Lume Luxe Hair Oil?",
  "session_id": "demo-session"
}
```

Pricing and stock are read live from MongoDB `Lume_Luxe.sellerproducts` active
products. If MongoDB cannot be reached, answers state that the current price or
availability cannot be verified instead of quoting stale KB values.

Chat request bodies must be JSON (`Content-Type: application/json`). In Windows
PowerShell 5.1, passing a hashtable directly to `Invoke-WebRequest -Body` sends
form-encoded data and causes a 422 even if `-ContentType application/json` is
set; use `ConvertTo-Json -Compress` as the body string instead. Likewise,
Windows PowerShell can mangle inline quotes with `curl.exe -d '{...}'`; use a
JSON file with `--data-binary "@file.json"` or `ConvertTo-Json`. A 422 from a
genuinely malformed request is expected validation behavior and returns a
friendly `detail` without internals.

## Frontend

Local development uses the allowlisted origin `http://localhost:5173`. The
React frontend is served by Vite:

```powershell
cd E:\git\RAG-Chatbot\frontend
npm install
npm run dev
```

Vite binds `localhost` on port `5173` with `strictPort` and proxies same-origin
`/api/*` to the loopback backend `http://127.0.0.1:8000` (the `/api` prefix is
stripped; `CHAT_API_PROXY_TARGET` can override the target server-side). No
`frontend/.env` value is needed locally. `src/config/api.js` resolves the API
base as `VITE_CHAT_API_URL` → `window.LUMELUXE_CHAT_API_URL` → `/api` in
development → the deployed HTTPS backend in production builds. `VITE_*` values
are public; only public, non-secret values belong there.

For a phone on the same Wi-Fi, keep the backend loopback-only and run
`npm run dev:lan` (Vite binds `0.0.0.0:5173`); open
`http://<computer-lan-ip>:5173/` on the phone. Allow Node.js on Private
networks if Windows Firewall prompts; the LAN IP can change without source
edits. Do not add LAN origins to backend CORS. Optional direct LAN backend
binding (`uvicorn --host 0.0.0.0` plus a Windows Firewall Private-profile rule
for TCP 8000) is not recommended and was not applied; it exposes the backend
to the LAN and would not let a LAN page origin call it cross-origin under the
unchanged allowlist. For a production build run `npm run build` and deploy
`frontend/dist/` as a static site; production builds default to
`https://lumeluxe-chatbot-6fe84.containers.snapdeploy.app` (no localhost/LAN
URLs in the bundle). Current production frontend origin:
`https://lumeluxe.vercel.app`; deployed backend:
`https://lumeluxe-chatbot-6fe84.containers.snapdeploy.app`.

## CORS

The backend allowlist is exact (owner decision A1/D3):

- `https://lumeluxe.vercel.app`
- `http://localhost:5173` (local development)

Methods are restricted to `GET`/`POST`, request headers to `Accept` and
`Content-Type`, and credentialed CORS is disabled. Wildcards, Vercel preview
origins, `http://127.0.0.1:5500`, and `https://lumeluxe.pk` are rejected until
the owner separately approves a change. The Vite `/api` development proxy is
same-origin from the browser's perspective and does not add any origin to the
backend allowlist; CORS configuration and middleware were not modified.

## Rate Limits and Retention

- `POST /chat` and `POST /chat/stream`: 15 requests/minute per client IP.
- `POST /chat/reset`: 10 requests/minute per client IP.
- Conversation memory: in-RAM only, 6 messages per session, 500 sessions max
  (LRU eviction), 30-minute idle expiry; cleared by `/chat/reset` for that
  session or by backend restart. No transcripts are persisted or logged.
- `/metrics` exposes aggregate operational counters/latency only, with no
  message content, session IDs, IPs, or per-user analytics. Logs record request
  path/status and exception type only.

## Knowledge Base Updates

Use the staged, approval-gated workflow documented in `scripts/README.md`
(`python scripts\kb_maintenance.py stage|validate|index-staged|verify-staged`).
Live `data/cleaned` and `chroma_db` must not be replaced without a backup and
explicit human approval; `apply` and `rollback` require approval flags. Keep
backups outside the repository and do not commit `chroma_db` runtime artifacts.

## Client Demo Workflow

```text
Deploy
  -> Developer verification
  -> Public demo URL
  -> Client desktop/mobile testing
  -> Feedback
  -> Fixes
  -> Redeploy
  -> Client approval
```

## Website Integration (Not Started — Requires Separate Approval)

Native React storefront integration and retirement of the standalone frontend
remain Stage 5 decisions and are not implemented. Stage 4 exposes entry points
only: `frontend/src/index.js` (`ChatWidget`, `resolveApiBase`,
`useChatEngine`) and the scoped stylesheet `frontend/src/styles/chat.css`. No
storefront, backend logic, CORS, rate-limit, retention or production
configuration changes were made.

## Free-Tier Note

The free backend host may sleep after inactivity, so the first request after
idle time can be slower and may return a waking page. Keep-warm/paid hosting
was not selected; the UI shows an explicit waking/retry state.
