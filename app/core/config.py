import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

CONTACT_INFO = """Need more help?
🌐 Website: https://lumeluxe.pk
📞 Phone: +92 331 6640555"""

GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b")

# Live product catalogue (MongoDB) — read-only, bounded timeouts.
MONGO_URI = os.environ.get("MONGO_URI", "")
MONGO_TIMEOUT_MS = int(os.environ.get("MONGO_TIMEOUT_MS", "6000"))

# Exact browser origins allowed to call the API (owner decision A1/D3).
ALLOWED_ORIGINS = (
    "https://lumeluxe.vercel.app",
    "http://localhost:5173",
)
