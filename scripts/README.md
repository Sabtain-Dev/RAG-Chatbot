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
```

## 3. Install the Playwright browser

The scraper requires the Chromium build that matches the installed Playwright
package:

```powershell
python -m playwright install chromium
```

If the download times out, rerun the command. Playwright retries alternate
download locations automatically.

## 4. Stop the running backend

If the API server is running, press `Ctrl+C` in its terminal before rebuilding
the knowledge base.

## 5. Scrape the latest website content

```powershell
python scripts\scrape.py
```

The scraper writes the latest pages to `data/raw`.

## 6. Clean the scraped data

```powershell
python scripts\clean_data.py
```

This removes boilerplate and writes processed files to `data/cleaned`.

## 7. Fetch the latest product catalog

```powershell
python scripts\ingest_from_db.py
```

This replaces `data/cleaned/products.txt` with active products from MongoDB,
including current prices, stock, descriptions, categories, and tags.

## 8. Rebuild the vector database

```powershell
python scripts\index_documents.py
```

This clears the existing ChromaDB collection and creates embeddings from the
latest cleaned files.

## 9. Verify the update

```powershell
python -m pytest -v
```

When the tests pass, start the backend:

```powershell
python -m uvicorn app.main:app --reload
```

The API is available at `http://127.0.0.1:8000`.

## 10. Start the frontend

In a second PowerShell terminal:

```powershell
cd E:\git\RAG-Chatbot\frontend
& ..\.venv\Scripts\python.exe -m http.server 8081
```

Open `http://localhost:8081`.

## Complete update sequence

```powershell
cd E:\git\RAG-Chatbot
.\.venv\Scripts\Activate.ps1

python -m playwright install chromium
python scripts\scrape.py
python scripts\clean_data.py
python scripts\ingest_from_db.py
python scripts\index_documents.py
python -m pytest -v
python -m uvicorn app.main:app --reload
```

Run this sequence whenever website content, product prices, availability,
descriptions, or catalog entries change.
