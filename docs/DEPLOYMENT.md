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
the waking state with bounded retry.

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

## Frontend

Local development must use the allowlisted origin `http://localhost:5173`:

```powershell
cd E:\git\RAG-Chatbot\frontend
..\.venv\Scripts\python.exe -m http.server 5173 --bind 127.0.0.1
```

Deploy `frontend/` as a static site and configure it to call the public backend
URL over HTTPS, not localhost. Current production frontend origin:
`https://lumeluxe.vercel.app`; deployed backend:
`https://lumeluxe-chatbot-6fe84.containers.snapdeploy.app`.

## CORS

The backend allowlist is exact (owner decision A1/D3):

- `https://lumeluxe.vercel.app`
- `http://localhost:5173` (local development)

Methods are restricted to `GET`/`POST`, request headers to `Accept` and
`Content-Type`, and credentialed CORS is disabled. Wildcards, Vercel preview
origins, `http://127.0.0.1:5500`, and `https://lumeluxe.pk` are rejected until
the owner separately approves a change.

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
are Stage 4/5 decisions and remain out of scope until separately approved.

## Free-Tier Note

The free backend host may sleep after inactivity, so the first request after
idle time can be slower and may return a waking page. Keep-warm/paid hosting
was not selected; the UI shows an explicit waking/retry state.
