"""Customer-facing output safety helpers (Problems C and E).

Internal product/database identifiers and source-file identifiers must never
reach customers. Contact information must always include the approved
clickable WhatsApp chat link, and only when the answer is actually a contact /
help answer (or one of the fixed fallback/error answers that already contains
LumeLuxe contact details).
"""
from __future__ import annotations

import re

from app.core.config import WHATSAPP_CHAT_URL

OBJECT_ID_WRAPPER_RE = re.compile(
    r"(?i)\bObjectId\(\s*['\"]?[0-9a-f]{24}['\"]?\s*\)"
)
PRODUCT_HEX_RE = re.compile(r"(?i)\bproduct[_-][0-9a-f]{24}\b")
PRODUCT_TOKEN_RE = re.compile(r"(?i)\bproduct_[a-z0-9_]+\b")
HEX_24_RE = re.compile(r"(?i)(?<![0-9a-f])[0-9a-f]{24}(?![0-9a-f])")

WHATSAPP_LABEL = "WhatsApp"

CONTACT_DETAIL_MARKERS = (
    "wa.me/923316640555",
    "923316640555",
    "0331-6640555",
    "0331 6640555",
    "03316640555",
    "+92 331 6640555",
    "+923316640555",
    "331 6640555",
    "3316640555",
    "lumeluxe.pk",
    "whatsapp",
    "need more help",
    "contact the lumeluxe team",
    "contact lumeluxe",
    "contact the lumeluxe",
    "contact our team",
    "contact support",
    "reach the lumeluxe team",
)


def _redact_core(text: str) -> str:
    cleaned = str(text or "")
    if not cleaned:
        return ""
    cleaned = OBJECT_ID_WRAPPER_RE.sub("", cleaned)
    cleaned = PRODUCT_HEX_RE.sub("", cleaned)
    cleaned = PRODUCT_TOKEN_RE.sub("", cleaned)
    cleaned = HEX_24_RE.sub("", cleaned)
    # Tidy up the whitespace/punctuation gaps left behind without touching
    # markdown formatting (bold, lists, links, etc.).
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"[ \t]+([,.;:!?])", r"\1", cleaned)
    cleaned = re.sub(r"\(\s*\)", "", cleaned)
    cleaned = re.sub(r"\[\s*\]", "", cleaned)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned


def redact_internal_ids(text: str) -> str:
    """Remove Mongo/ObjectId, 24-char hex IDs and product_ identifiers."""
    return _redact_core(text).strip()


def _contains_contact_details(text: str) -> bool:
    lowered = str(text or "").lower()
    return any(marker in lowered for marker in CONTACT_DETAIL_MARKERS)


def ensure_contact_whatsapp(text: str) -> str:
    """Append the approved WhatsApp link when an answer provides contact info.

    The operation is append-only so streaming can send the suffix once the
    completed answer is known. It never modifies unrelated answers.
    """
    answer = str(text or "")
    if not answer.strip():
        return answer
    if WHATSAPP_CHAT_URL in answer:
        return answer
    if not _contains_contact_details(answer):
        return answer
    suffix = f"\U0001f4ac {WHATSAPP_LABEL}: {WHATSAPP_CHAT_URL}"
    if "Need more help?" in answer or "\n" in answer.strip():
        return answer.rstrip() + "\n" + suffix
    return answer.rstrip() + "\n\n" + suffix


def _potential_hold_length(text: str) -> int:
    """Length of a trailing suffix that might grow into an internal ID."""
    hold = 0
    if not text:
        return 0
    # product_... token (file/source identifier): hold the whole trailing token
    # or a trailing prefix that could still become ``product_`` / ``product-``.
    match = re.search(r"(?i)product[_-][a-z0-9_]*$", text)
    if match:
        hold = max(hold, len(text) - match.start())
    else:
        prefix = re.search(r"(?i)(?:product|produc|produ|prod|pro|pr|p)$", text)
        if prefix:
            candidate = prefix.group(0).lower()
            if "product_".startswith(candidate) or "product-".startswith(candidate):
                hold = max(hold, len(candidate))
    # ObjectId(...) wrapper: hold until its closing parenthesis arrives, or
    # while the trailing text is still an incomplete "ObjectId" prefix.
    match = re.search(r"(?i)objectid\([^)]*$", text)
    if match:
        hold = max(hold, len(text) - match.start())
    else:
        prefix = re.search(r"(?i)(?:objectid\(?|objecti|object|objec|obje|obj|ob|o)$", text)
        if prefix:
            candidate = prefix.group(0).lower()
            if "objectid(".startswith(candidate):
                hold = max(hold, len(candidate))
    # Partial 24-character hex identifier at a token boundary.
    match = re.search(r"(?i)([0-9a-f]{1,23})$", text)
    if match:
        start = match.start(1)
        if start == 0 or not text[start - 1].isalnum():
            hold = max(hold, len(match.group(1)))
    return min(hold, len(text))


class StreamRedactor:
    """Redact internal IDs across streaming token boundaries.

    Holds back only a small trailing fragment that could still become an
    internal identifier, so progressive text is preserved and never lost.
    """

    def __init__(self) -> None:
        self._buffer = ""

    def feed(self, chunk: str) -> str:
        self._buffer += str(chunk or "")
        if not self._buffer:
            return ""
        hold = _potential_hold_length(self._buffer)
        cut = len(self._buffer) - hold
        if cut <= 0:
            return ""
        safe_prefix = self._buffer[:cut]
        self._buffer = self._buffer[cut:]
        return _redact_core(safe_prefix)

    def flush(self) -> str:
        remaining = self._buffer
        self._buffer = ""
        return _redact_core(remaining)
