import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

WHATSAPP_CHAT_URL = (
    "https://wa.me/923316640555?text=Hello!%20I%20would%20like%20to%20place%20an%20order."
    "%20Please%20guide%20me%20with%20the%20details."
)

CONTACT_INFO = f"""Need more help?
🌐 Website: https://lumeluxe.pk
📞 Phone: +92 331 6640555
💬 WhatsApp: {WHATSAPP_CHAT_URL}"""

GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b")
# A complete, concise answer needs headroom; 350 tokens truncated longer
# product/policy answers. Keep the cap moderate to avoid rambling output.
GROQ_MAX_TOKENS = max(200, int(os.environ.get("GROQ_MAX_TOKENS", "700")))

# Live product catalogue (MongoDB) — read-only, bounded timeouts.
MONGO_URI = os.environ.get("MONGO_URI", "")
MONGO_TIMEOUT_MS = int(os.environ.get("MONGO_TIMEOUT_MS", "6000"))

# Exact browser origins allowed to call the API (owner decision A1/D3).
ALLOWED_ORIGINS = (
    "https://lumeluxe.vercel.app",
    "http://localhost:5173",
)
