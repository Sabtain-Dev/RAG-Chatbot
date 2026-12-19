# Knowledge Base Update Guide

Use this guide to refresh the chatbot with the latest website and MongoDB
product data.

Run every command from the project root:

```powershell
cd E:\git\RAG-Chatbot
```

## 1. Activate the Python 3.14 environment

```powershell
.\.venv\Scripts\Activate.ps1
python --version
```

The version command should display `Python 3.14.x`.

If `.venv` does not exist or was created with another Python version, recreate
it:

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

## 2. Configure environment variables

Ensure `.env` exists in the project root and contains:

```env
MONGO_URI=your_mongodb_connection_string
GROQ_API_KEY=your_groq_api_key
GROQ_MODEL=openai/gpt-oss-20b
MONGO_TIMEOUT_MS=6000
```

`MONGO_TIMEOUT_MS` is optional and defaults to `6000`. Never commit `.env`.

## 3. Install the Playwright browser

The scraper requires the Chromium build that matches the installed Playwright
package:

```powershell
python -m playwright install chromium
```

If the download times out, rerun the command. Playwright retries alternate
download locations automatically.

## 4. Use the staged, approval-gated workflow (recommended)

Do not replace or delete live `data/cleaned` or `chroma_db` files as part of
normal maintenance. `scripts/kb_maintenance.py` stages and validates a proposed
knowledge base in a separate directory first, then builds an isolated Chroma
index for retrieval checks. Live files and the live index are never touched by
these four commands:

```powershell
# 1. Build a proposed cleaned KB in a NEW staging folder
python scripts\kb_maintenance.py stage --source data\cleaned --staged "$env:TEMP\lumeluxe-kb-stage"

# 2. Validate schema, duplicates, metadata, mojibake, stale price/stock and
#    source integrity (writes validation_report.json in the staging folder)
python scripts\kb_maintenance.py validate --staged "$env:TEMP\lumeluxe-kb-stage"

# 3. Build a separate Chroma index (never use the live chroma_db path here)
python scripts\kb_maintenance.py index-staged --staged "$env:TEMP\lumeluxe-kb-stage" --chroma "$env:TEMP\lumeluxe-kb-chroma"

# 4. Run retrieval smoke checks against the isolated index
python scripts\kb_maintenance.py verify-staged --staged "$env:TEMP\lumeluxe-kb-stage" --chroma "$env:TEMP\lumeluxe-kb-chroma"
```

`stage` excludes duplicate legacy `product_*.txt` files, repairs mojibake and
keeps product commercial fields (price, stock, discount) out of the knowledge
base: MongoDB is the live authority for those values at answer time.

**Human approval checkpoint required before live replacement.** `apply` and
`rollback` refuse to run without explicit approval flags and a backup path:

```powershell
# ONLY after owner review of the staged validation/verify reports and an
# explicit human approval decision:
python scripts\kb_maintenance.py apply --staged "$env:TEMP\lumeluxe-kb-stage" --backup-dir "$env:TEMP\lumeluxe-kb-backup" --approved-by "<approver>" --confirm-apply --confirm-live

# Restore from a backup if a rollback is approved:
python scripts\kb_maintenance.py rollback --backup-dir "$env:TEMP\lumeluxe-kb-backup" --approved-by "<approver>" --confirm-rollback
```

Keep backups outside the repository. Never run `apply` or `rollback` without
explicit owner approval; see the Phase 0 backup under
`C:\Users\muham\AppData\Local\Temp\opencode\RAG-Chatbot-backups\`.

## 5. Legacy direct rebuild (only with backup and owner approval)

The legacy steps below write directly to `data/cleaned` and clear/replace the
live ChromaDB collection. They are **not** the default workflow. Take a backup
outside the repository and obtain owner approval before running them.

### 5.1 Stop the running backend

If the API server is running, press `Ctrl+C` in its terminal before rebuilding
the knowledge base.

### 5.2 Scrape the latest website content

```powershell
python scripts\scrape.py
```

The scraper writes the latest pages to `data/raw`.

### 5.3 Clean the scraped data

```powershell
python scripts\clean_data.py
```

This removes boilerplate and writes processed files to `data/cleaned`.

### 5.4 Fetch the latest product catalog

```powershell
python scripts\ingest_from_db.py
```

This replaces `data/cleaned/products.txt` with active products from MongoDB,
including current prices, stock, descriptions, categories, and tags.

### 5.5 Rebuild the vector database

```powershell
python scripts\index_documents.py
```

This clears the existing ChromaDB collection and creates embeddings from the
latest cleaned files.

## 6. Verify the update

```powershell
python -m pytest -q
cd frontend
npm test
```

When the tests pass, start the backend:

```powershell
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

The API is available at `http://127.0.0.1:8000`.

## 7. Start the frontend

In a second PowerShell terminal, start the React (Vite) frontend on port
`5173` (the local origin in the backend CORS allowlist):

```powershell
cd E:\git\RAG-Chatbot\frontend
npm install
npm run dev
```

Open `http://localhost:5173`. Vite uses `strictPort` on `5173`. In development
the page calls same-origin `/api/*`; Vite proxies that to
`http://127.0.0.1:8000` with the `/api` prefix stripped, so no
`frontend/.env` value is required locally. `VITE_CHAT_API_URL` (public only)
remains an optional override; see `frontend/.env.example`. For a phone on the
same Wi-Fi, keep the backend loopback-only and run `npm run dev:lan`, then
open `http://<computer-lan-ip>:5173/` on the phone (allow Node.js on Private
networks if Windows Firewall prompts; the LAN IP can change without edits).
Do not add LAN origins to CORS. The legacy static `python -m http.server`
workflow is retired; see `frontend/README.md` for details and the `/v1/models`
development-harness noise note.

## Legacy complete update sequence

Only with a fresh external backup and explicit owner approval:

```powershell
cd E:\git\RAG-Chatbot
.\.venv\Scripts\Activate.ps1

python -m playwright install chromium
python scripts\scrape.py
python scripts\clean_data.py
python scripts\ingest_from_db.py
python scripts\index_documents.py
python -m pytest -q
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Prefer the staged workflow in section 4. Run it whenever website content,
product descriptions, or catalog entries change; live prices and stock are
always read from MongoDB at answer time.
