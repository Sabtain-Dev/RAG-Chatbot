import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import List, Optional, Tuple

from app.chatbot.generator import (
    IncompleteGenerationError,
    generate,
    generate_stream,
)
from app.chatbot.memory import memory
from app.chatbot.output_safety import (
    StreamRedactor,
    ensure_contact_whatsapp,
    redact_internal_ids,
)
from app.chatbot.product_catalog import (
    CatalogSnapshot,
    LiveProduct,
    ProductMatch,
    ProductMatcher,
    build_matcher,
    format_money,
    get_live_catalog,
    normalize_text,
)
from app.chatbot.retriever import BROADER_DISTANCE_THRESHOLD, retrieve
from app.core.config import CONTACT_INFO
from app.core.metrics import metrics
from app.models.chat import ChatRequest, ChatResponse

GREETINGS = {
    "hi", "hello", "hey", "good morning", "good evening", "good afternoon",
    "hi there", "hey there",
}
THANKS = {
    "thank you", "thanks", "thank you for the help", "thanks for the help",
    "thanks a lot", "thank you so much",
}
BYE = {
    "bye", "goodbye", "see you", "bye bye", "have a good day", "good night",
}

PREAMBLE_REGEX = re.compile(
    r"^(hi|hello|hey|good morning|good afternoon|good evening|please|could you|can you|tell me|i want to know|i was wondering|do you know)\b[!\.,\s]*",
    re.IGNORECASE,
)

PRONOUN_REFERENCE_RE = re.compile(
    r"\b(?:it|its|it's|they|them|their|theirs|those|these)\b", re.IGNORECASE
)
STRONG_DEMONSTRATIVE_RE = re.compile(
    r"\b(?:that product|this product|the product|that item|this item|the item|"
    r"that one|this one|the same one|that|this)\b",
    re.IGNORECASE,
)
DEMONSTRATIVE_RE = re.compile(
    r"\b(?:that|this|those|these|that product|this product|the product|"
    r"that one|this one|the same one)\b",
    re.IGNORECASE,
)
ORDINAL_RE = re.compile(
    r"\b(?:the\s+)?(first|second|third|last|former|latter)(?:\s+(?:one|product|item))?\b",
    re.IGNORECASE,
)
OTHER_RE = re.compile(
    r"\b(?:(?:the\s+)?other(?:\s+(?:one|product|item))?|another(?:\s+(?:one|product|item))?)\b",
    re.IGNORECASE,
)
QUERY_INTENT_RE = re.compile(
    r"\b(price|prices|cost|costs|how much|stock|in stock|out of stock|availability|"
    r"available|original price|discount|discounts|save|saving|savings|cheap|cheaper|"
    r"expensive|compare|comparison|ingredients?|benefits?|details?|description)\b",
    re.IGNORECASE,
)
PRICE_INTENT_RE = re.compile(
    r"\b(price|prices|cost|costs|how much|discount|discounts|original price|"
    r"save|saving|savings|cheap|cheaper|cheapest|expensive|more expensive|"
    r"most expensive|costs? more|costs? less|compare|comparison|vs|versus)\b",
    re.IGNORECASE,
)
STOCK_INTENT_RE = re.compile(
    r"\b(stock|in stock|out of stock|availability|available|inventory)\b", re.IGNORECASE
)
ORIGINAL_PRICE_RE = re.compile(r"\boriginal price\b|\bbefore discount\b", re.IGNORECASE)
DISCOUNT_INTENT_RE = re.compile(
    r"\b(discount|discounts|save|saving|savings|how much do i save|how much can i save)\b",
    re.IGNORECASE,
)
COMPARISON_INTENT_RE = re.compile(
    r"\b(compare|comparison|vs|versus|cheaper|cheapest|more expensive|most expensive|"
    r"costs? more|costs? less|difference between|difference in price|which costs?|"
    r"which (?:one )?is (?:more|less|cheaper|expensive))\b",
    re.IGNORECASE,
)
DESCRIPTIVE_INTENT_RE = re.compile(
    r"\b(tell me about|describe|description|benefits?|ingredients?|good for|"
    r"better for|suitable for|best for|recommended for|used for|"
    r"net weight|weight|volume|size|what does .* do|how does .* work)\b",
    re.IGNORECASE,
)
BENEFIT_INTENT_RE = re.compile(
    r"\b(benefits?|advantages?|good for|used for|what does .* do)\b",
    re.IGNORECASE,
)
CATALOGUE_LIST_RE = re.compile(
    r"\b(products?|items?|catalogue|catalog|range|everything|all)\b", re.IGNORECASE
)
LIST_QUERY_RE = re.compile(
    r"\b(what|which|list|show|give|tell|price|prices|cost|stock|available|availability)\b",
    re.IGNORECASE,
)
OUT_OF_SCOPE_CREATIVE_RE = re.compile(
    r"\b(?:write|create|compose|generate|tell)\b[^.!?]*\b"
    r"(?:poem|story|song|joke|rap|haiku|script)\b",
    re.IGNORECASE,
)
UNKNOWN_PRODUCT_PREFIX_STOPWORDS = {
    "a", "an", "about", "availability", "can", "current", "cost", "costs",
    "do", "does", "for", "how", "is", "me", "much", "my", "of", "please",
    "price", "prices", "stock", "tell", "the", "what", "which", "you",
}

PRICE_LINE_RE = re.compile(r"^\s*(?:Price|Original Price|Availability)\s*:.*$", re.IGNORECASE | re.MULTILINE)
PRICE_TOKEN_RE = re.compile(r"(?:Rs\.?|PKR|\$)\s*[\d,]+(?:\.\d+)?", re.IGNORECASE)
STOCK_TOKEN_RE = re.compile(r"\b(?:In Stock|Out of Stock)\b", re.IGNORECASE)
OFFER_TOKEN_RE = re.compile(r"\b\d+(?:\.\d+)?%\s*OFF\b", re.IGNORECASE)

MAX_CONTEXT_CHARS = 6000
MAX_DOC_CHARS = 1200
MAX_LIVE_BLOCK_PRODUCTS = 8

FALLBACK_PREFIX = "I couldn't find this information in the LumeLuxe store information."


def _join_names(names: List[str]) -> str:
    names = [n for n in names if n]
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]} and {names[1]}"
    return ", ".join(names[:-1]) + f", and {names[-1]}"


def _sanitize_kb_document(text: str) -> str:
    """
    Remove stale price/stock signals from KB excerpts. Live MongoDB facts are
    injected separately and are authoritative (B4/B5).
    """
    cleaned = PRICE_LINE_RE.sub("", str(text or ""))
    cleaned = PRICE_TOKEN_RE.sub("[price omitted]", cleaned)
    cleaned = STOCK_TOKEN_RE.sub("[availability omitted]", cleaned)
    cleaned = OFFER_TOKEN_RE.sub("[offer omitted]", cleaned)
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _format_percent(value: Optional[Decimal]) -> str:
    if value is None:
        return ""
    value = Decimal(value)
    if value == value.to_integral_value():
        return str(int(value))
    return f"{value.normalize():f}"


def _build_context(documents: list[dict], live_block: str = "") -> str:
    """Bounded, labelled context with live facts first and stale prices removed."""
    parts: List[str] = []
    used = 0
    if live_block:
        parts.append(live_block)
        used += len(live_block)

    for i, item in enumerate(documents):
        meta = item.get("metadata") or {}
        text = redact_internal_ids(_sanitize_kb_document(item.get("document", "")))
        if not text:
            continue
        if len(text) > MAX_DOC_CHARS:
            text = text[: MAX_DOC_CHARS - 1].rstrip() + "…"
        if meta.get("source") == "product":
            product_name = redact_internal_ids(str(meta.get("product_name", "Unknown")))
            category = redact_internal_ids(str(meta.get("category", "General")))
            if not product_name or product_name == "Unknown":
                product_name = "Product"
            if not category:
                category = "General"
            header = (
                f"[Chunk {i+1} | Product: {product_name} | "
                f"Category: {category}]"
            )
        else:
            page_name = redact_internal_ids(str(meta.get("page", "Website")))
            if not page_name or "product_" in str(meta.get("page", "")).lower():
                page_name = "Product details"
            header = f"[Chunk {i+1} | Page: {page_name}]"
        block = f"{header}\n{text}"
        if used + len(block) + 2 > MAX_CONTEXT_CHARS:
            break
        parts.append(block)
        used += len(block) + 2
    return "\n\n".join(parts)

@dataclass
class Resolution:
    query: str
    products: List[str] = field(default_factory=list)
    clarify: Optional[str] = None
    used_history: bool = False
    intent_text: str = ""

@dataclass
class Prepared:
    session_id: str
    kind: str  # "answer" | "generate"
    answer: str = ""
    sources_found: bool = False
    question: str = ""
    context: str = ""
    history: Optional[List[dict]] = None

class RAGService:

    def __init__(self, top_k: int = 5):
        self.top_k = top_k

    # ---------- Intent / resolution ----------
    def _check_conversational_intent(self, message: str) -> Optional[str]:
        cleaned = message.strip().lower().rstrip("!.,?")
        if cleaned in GREETINGS:
            return "Hello! Welcome to Lumeluxe. How can I assist you with our skincare and beauty products today?"
        if cleaned in THANKS:
            return "You're very welcome! Let me know if you need help with anything else."
        if cleaned in BYE:
            return "Goodbye! Have a wonderful day and thank you for visiting Lumeluxe!"
        return None

    @staticmethod
    def _check_out_of_scope_creative_request(message: str) -> Optional[str]:
        if OUT_OF_SCOPE_CREATIVE_RE.search(message):
            return (
                "I can help with LumeLuxe products, prices, delivery, and store policies. "
                "Please ask a store-related question."
            )
        return None

    @staticmethod
    def _has_specific_unknown_product(
        message: str,
        matches: List[ProductMatch],
    ) -> bool:
        """Detect a named unknown product that only matched a generic alias."""
        normalized = normalize_text(message)
        for match in matches:
            if len(match.keys) <= 1:
                continue
            prefix = normalized[: match.start]
            meaningful = [
                token
                for token in prefix.split()
                if token not in UNKNOWN_PRODUCT_PREFIX_STOPWORDS
            ]
            if len(meaningful) >= 2:
                return True
        return False

    def _clean_search_query(self, message: str) -> str:
        cleaned = message.strip()
        while True:
            new_cleaned = PREAMBLE_REGEX.sub("", cleaned).strip()
            if new_cleaned == cleaned or not new_cleaned:
                break
            cleaned = new_cleaned
        return cleaned if len(cleaned) > 2 else message

    @staticmethod
    def _history_question(message: str) -> bool:
        cleaned = message.lower()
        return (
            "what product were we discussing" in cleaned
            or "what were we discussing" in cleaned
            or "which product were we discussing" in cleaned
            or "which product were we talking about" in cleaned
        )

    def _answer_history_question(self, history: List[dict], matcher: ProductMatcher) -> str:
        if not history:
            return (
                "We haven't discussed a specific product yet. Ask me about any "
                "LumeLuxe product and I'll help."
            )
        for turn in reversed(history):
            keys = matcher.match_keys(turn.get("content", ""))
            if keys:
                names = [matcher.display_name(k) for k in keys]
                return f"We were discussing {_join_names(names)}."
        return (
            "I couldn't find a specific product in our recent conversation. "
            "Please tell me which product you mean and I'll help."
        )

    @staticmethod
    def _ordinal_index(message: str) -> Optional[Tuple[str, Optional[int]]]:
        if OTHER_RE.search(message):
            return ("other", None)
        match = ORDINAL_RE.search(message)
        if not match:
            return None
        word = match.group(1).lower()
        mapping = {"first": 0, "former": 0, "second": 1, "latter": 1, "third": 2, "last": -1}
        return ("ordinal", mapping[word])

    @staticmethod
    def _inherited_intent(message: str, history: List[dict]) -> str:
        """Carry the previous user intent across short switching follow-ups."""
        if QUERY_INTENT_RE.search(message) or not history:
            return ""
        if len(message.strip().split()) > 7:
            return ""
        for turn in reversed(history):
            if turn.get("role") != "user":
                continue
            content = str(turn.get("content", ""))
            if QUERY_INTENT_RE.search(content):
                return content
        return ""

    def _resolve_request(self, message: str, history: List[dict], matcher: ProductMatcher) -> Resolution:
        compare_intent = bool(COMPARISON_INTENT_RE.search(message))
        inherited_intent = self._inherited_intent(message, history)

        # 1) Direct product mention(s) — handles switching and multiple products.
        direct_matches = matcher.find_matches(message)
        if direct_matches:
            keys: List[str] = []
            for match in direct_matches:
                for key in match.keys:
                    if key not in keys:
                        keys.append(key)
            ambiguous_alias = any(len(match.keys) > 1 for match in direct_matches)
            descriptive_intent = bool(DESCRIPTIVE_INTENT_RE.search(message))
            specific_unknown = self._has_specific_unknown_product(message, direct_matches)
            if ambiguous_alias and len(keys) > 1 and specific_unknown:
                return Resolution(query=self._clean_search_query(message), products=[])
            if (
                ambiguous_alias
                and len(keys) > 1
                and not compare_intent
                and not descriptive_intent
            ):
                names = [matcher.display_name(k) for k in keys]
                return Resolution(
                    query="",
                    clarify=f"Which product do you mean: {_join_names(names)}?",
                )
            canonical = [matcher.display_name(k) for k in keys]
            query = f"{self._clean_search_query(message)} {' '.join(canonical)}".strip()
            return Resolution(
                query=query,
                products=keys,
                intent_text=inherited_intent,
            )

        # 2) Gather product mentions from recent conversation turns (newest first).
        groups: List[Tuple[str, List[str]]] = []
        for turn in reversed(history or []):
            turn_keys = matcher.match_keys(turn.get("content", ""))
            if turn_keys:
                groups.append((turn.get("role", ""), turn_keys))
        latest_group = groups[0][1] if groups else []
        assistant_group = next((keys for role, keys in groups if role == "assistant"), [])

        ordinal = self._ordinal_index(message)
        has_pronoun = bool(PRONOUN_REFERENCE_RE.search(message))
        has_demonstrative = bool(DEMONSTRATIVE_RE.search(message))
        has_strong_demonstrative = bool(STRONG_DEMONSTRATIVE_RE.search(message))
        has_ref = bool(ordinal) or has_pronoun or has_demonstrative
        has_intent = bool(QUERY_INTENT_RE.search(message))
        short_followup = (
            not has_ref
            and len(message.strip().split()) <= 4
            and has_intent
            and bool(latest_group)
        )

        if not (has_ref or short_followup):
            return Resolution(query=self._clean_search_query(message), products=[])

        if ordinal:
            kind, index = ordinal
            if not latest_group:
                return Resolution(
                    query="",
                    clarify="Which product are you asking about? Please include the product name.",
                )
            if kind == "other":
                if len(latest_group) >= 2:
                    if len(assistant_group) == 1 and assistant_group[0] in latest_group:
                        target = next(k for k in latest_group if k != assistant_group[0])
                        resolved = [target]
                    else:
                        names = [matcher.display_name(k) for k in latest_group]
                        return Resolution(
                            query="",
                            clarify=f"Which product do you mean: {_join_names(names)}?",
                        )
                else:
                    prior = [k for _, keys in groups[1:] for k in keys if k not in latest_group]
                    if prior:
                        resolved = [prior[0]]
                    else:
                        name = matcher.display_name(latest_group[0])
                        return Resolution(
                            query="",
                            clarify=f"Only {name} was recently discussed. Which other product do you mean?",
                        )
            else:
                assert index is not None
                try:
                    resolved = [latest_group[index]]
                except IndexError:
                    names = [matcher.display_name(k) for k in latest_group]
                    return Resolution(
                        query="",
                        clarify=f"Which product do you mean: {_join_names(names)}?",
                    )
        elif has_ref or short_followup:
            if not latest_group:
                if has_pronoun or has_strong_demonstrative:
                    return Resolution(
                        query="",
                        clarify="Which product are you asking about? Please include the product name.",
                    )
                # Weak demonstrative with no product context: treat as a normal query.
                return Resolution(query=self._clean_search_query(message), products=[])
            if len(latest_group) == 1:
                resolved = [latest_group[0]]
            elif compare_intent:
                resolved = list(latest_group)
            else:
                names = [matcher.display_name(k) for k in latest_group]
                return Resolution(
                    query="",
                    clarify=f"Which product do you mean: {_join_names(names)}?",
                )
        else:
            return Resolution(query=self._clean_search_query(message), products=[])

        canonical = [matcher.display_name(k) for k in resolved]
        query = f"{self._clean_search_query(message)} {' '.join(canonical)}".strip()
        return Resolution(
            query=query,
            products=resolved,
            used_history=True,
            intent_text=inherited_intent,
        )

    # ---------- Live facts / structured answers ----------
    @staticmethod
    def _live_unavailable_answer(subject: str = "") -> str:
        if subject:
            return (
                f"I can't verify the current price or availability of {subject} because the live "
                "product catalogue is temporarily unavailable. Please try again shortly, or "
                f"contact the LumeLuxe team:\n{CONTACT_INFO}"
            )
        return (
            "I can't verify current prices or availability because the live product catalogue is "
            "temporarily unavailable. Please try again shortly, or contact the LumeLuxe team:\n"
            f"{CONTACT_INFO}"
        )

    @staticmethod
    def _fallback_answer() -> str:
        return (
            f"{FALLBACK_PREFIX}\n\n"
            "Please try rephrasing your question, or contact the LumeLuxe team for help:\n"
            f"{CONTACT_INFO}"
        )

    @staticmethod
    def _friendly_error_answer() -> str:
        return (
            "The assistant is temporarily unavailable. Please try again in a moment, or "
            f"contact the LumeLuxe team for help:\n{CONTACT_INFO}"
        )

    @staticmethod
    def _answer_is_unavailable(answer: str) -> bool:
        lowered = re.sub(r"\s+", " ", str(answer or "").lower())
        return any(
            phrase in lowered
            for phrase in (
                "couldn't find",
                "could not find",
                "can't find",
                "cannot find",
                "didn't find",
                "did not find",
                "no information",
                "not listed in",
                "don't have any information",
                "don't have that information",
                "do not have any information",
                "do not have that information",
                "no relevant information",
                "not present in the provided",
                "not in the provided context",
                "unable to find",
                "couldn't locate",
                "could not locate",
                "not available in the provided",
                "not available in the context",
                "don't know",
                "do not know",
                "can't verify",
                "cannot verify",
                "not enough information",
            )
        )

    def _build_live_block(
        self,
        snapshot: CatalogSnapshot,
        matcher: ProductMatcher,
        matched_keys: List[str],
        documents: list[dict],
    ) -> str:
        if not snapshot.available:
            return (
                "LIVE CATALOGUE: unavailable. Do not state current prices or availability; "
                "clearly say live price/availability cannot be verified."
            )
        by_key = snapshot.by_key()
        selected: List[LiveProduct] = []
        for key in matched_keys:
            if key in by_key and by_key[key] not in selected:
                selected.append(by_key[key])
        if not selected:
            if len(snapshot.products) <= MAX_LIVE_BLOCK_PRODUCTS:
                selected = list(snapshot.products)
            else:
                seen = set()
                for doc in documents:
                    meta = doc.get("metadata") or {}
                    doc_name = meta.get("product_name") or ""
                    keys = matcher.match_keys(doc_name) or matcher.match_keys(str(doc.get("document", ""))[:400])
                    for key in keys:
                        if key in by_key and key not in seen:
                            seen.add(key)
                            selected.append(by_key[key])
                        if len(selected) >= MAX_LIVE_BLOCK_PRODUCTS:
                            break
                    if len(selected) >= MAX_LIVE_BLOCK_PRODUCTS:
                        break
        lines = ["LIVE CATALOGUE (authoritative for current price and availability):"]
        if not selected:
            lines.append("- No active live product data was returned.")
        for p in selected:
            price_txt = format_money(p.price) if p.price is not None else "not listed"
            orig_txt = format_money(p.original_price) if p.original_price is not None else "none listed"
            discount_txt = (
                f"{_format_percent(p.discount_percent)}%"
                if p.discount_percent is not None
                else "none listed"
            )
            stock_txt = "in stock" if p.in_stock else "out of stock"
            if p.in_stock and p.limited_stock:
                stock_txt += " (limited stock)"
            lines.append(
                f"- {p.name} | Category: {p.category} | Current price: {price_txt} | "
                f"Original price: {orig_txt} | Discount: {discount_txt} | Stock: {stock_txt}"
            )
        for key in matched_keys:
            if key not in by_key:
                lines.append(
                    f"- {matcher.display_name(key)}: not in the active live catalogue; "
                    "current price/availability cannot be verified."
                )
        return "\n".join(lines)

    def _structured_answer(
        self,
        message: str,
        resolution: Resolution,
        snapshot: CatalogSnapshot,
        matcher: ProductMatcher,
    ) -> Optional[Tuple[str, bool]]:
        lowered = message.lower()
        if "cookie" in lowered:
            return (
                "Yes. Cookies are used to enhance user experience and site navigation. "
                "Disabling cookies may affect some website functionality.",
                True,
            )

        keys = resolution.products
        by_key = snapshot.by_key()
        intent_text = resolution.intent_text or message
        compare_intent = bool(COMPARISON_INTENT_RE.search(intent_text))
        price_intent = bool(PRICE_INTENT_RE.search(intent_text))
        stock_intent = bool(STOCK_INTENT_RE.search(intent_text))
        original_intent = bool(ORIGINAL_PRICE_RE.search(intent_text))
        discount_intent = bool(DISCOUNT_INTENT_RE.search(intent_text))
        descriptive_intent = bool(DESCRIPTIVE_INTENT_RE.search(intent_text))
        price_or_stock = original_intent or discount_intent or price_intent or stock_intent

        # Comparisons of multiple catalogue products.
        if keys and compare_intent and len(keys) >= 2 and not descriptive_intent:
            if not snapshot.available:
                names = _join_names([matcher.display_name(k) for k in keys])
                return self._live_unavailable_answer(names), False
            live_products: List[LiveProduct] = []
            missing: List[str] = []
            for key in keys:
                product = by_key.get(key)
                if product is None or product.price is None:
                    missing.append(matcher.display_name(key))
                else:
                    live_products.append(product)
            if missing:
                return (
                    f"I can't verify the current price of {_join_names(missing)} from the live "
                    "product catalogue right now, so I can't compare them accurately."
                ), False
            lines = []
            for product in live_products:
                lines.append(
                    f"- {product.name}: {format_money(product.price)} "
                    f"({'in stock' if product.in_stock else 'out of stock'})"
                )
            highest = max(product.price for product in live_products)
            top = [p.name for p in live_products if p.price == highest]
            if len({p.price for p in live_products}) == 1:
                verdict = "They are all the same price."
            elif len(top) == 1:
                verdict = f"{top[0]} costs more."
            else:
                verdict = f"{_join_names(top)} are tied for the highest price."
            answer = "Based on the live product catalogue:\n" + "\n".join(lines) + "\n" + verdict
            return answer, True

        # Specific product(s) price/stock questions (descriptive questions use KB + live context).
        if keys and price_or_stock and not descriptive_intent:
            if len(keys) > 1:
                if not snapshot.available:
                    return self._live_unavailable_answer(_join_names([matcher.display_name(k) for k in keys])), False
                lines = []
                missing = []
                for key in keys:
                    product = by_key.get(key)
                    if product is None or product.price is None:
                        missing.append(matcher.display_name(key))
                        continue
                    price_txt = format_money(product.price)
                    stock_txt = "in stock" if product.in_stock else "out of stock"
                    extra = ""
                    if original_intent and product.original_price is not None:
                        extra = f" (original price {format_money(product.original_price)})"
                    lines.append(f"- {product.name}: {price_txt}{extra}, {stock_txt}")
                answer = "Based on the live product catalogue:\n" + "\n".join(lines)
                if missing:
                    answer += (
                        f"\nI can't verify the current price or availability of {_join_names(missing)} "
                        "from the live product catalogue right now."
                    )
                    return answer, bool(lines)
                return answer, True

            key = keys[0]
            name = matcher.display_name(key)
            if not snapshot.available:
                return self._live_unavailable_answer(name), False
            product = by_key.get(key)
            if product is None:
                return (
                    f"{name} is not listed in the active live product catalogue, so I can't "
                    "verify its current price or availability."
                ), False
            if product.price is None:
                return (
                    f"The live product catalogue does not list a current price for {product.name}, "
                    "so I can't verify its price right now."
                ), False
            price_txt = format_money(product.price)
            stock_txt = "in stock" if product.in_stock else "out of stock"
            if stock_txt == "in stock" and product.limited_stock:
                stock_txt += " (limited stock)"

            if original_intent:
                if product.original_price is not None:
                    return (
                        f"The original price of {product.name} is {format_money(product.original_price)}. "
                        f"The current price is {price_txt}."
                    ), True
                return (
                    f"The live catalogue does not list a separate original price for {product.name}. "
                    f"The current price is {price_txt}."
                ), True

            if discount_intent:
                if product.original_price is not None and product.original_price > product.price:
                    saving = product.original_price - product.price
                    discount_txt = ""
                    if product.discount_percent is not None:
                        discount_txt = f" The catalogue lists a {_format_percent(product.discount_percent)}% discount."
                    return (
                        f"Based on the live catalogue, {product.name} is currently {price_txt} "
                        f"(original price {format_money(product.original_price)}), so you save "
                        f"{format_money(saving)}.{discount_txt}"
                    ), True
                return (
                    f"The live catalogue does not list a current discount for {product.name}. "
                    f"The current price is {price_txt}."
                ), True

            if price_intent:
                answer = f"The current price of {product.name} is {price_txt}."
                if product.original_price is not None:
                    answer += f" Original price: {format_money(product.original_price)}."
                answer += f" It is currently {stock_txt}."
                return answer, True

            # stock-only intent
            answer = f"{product.name} is currently {stock_txt} according to the live product catalogue."
            return answer, True

        listing_intent = bool(
            CATALOGUE_LIST_RE.search(message)
            and LIST_QUERY_RE.search(message)
            and not descriptive_intent
        )

        # Catalogue-wide price/stock or product-list questions without a specific product.
        if (price_or_stock or listing_intent) and not descriptive_intent and not keys:
            if CATALOGUE_LIST_RE.search(message) and LIST_QUERY_RE.search(message):
                if not snapshot.available:
                    return self._live_unavailable_answer(), False
                products = list(snapshot.products)
                cat_filtered = []
                normalized_message = unicodedata.normalize("NFKC", lowered)
                for product in products:
                    cat = product.category.lower()
                    if cat and (
                        cat in normalized_message
                        or cat.replace("care", " care") in normalized_message
                    ):
                        cat_filtered.append(product)
                selected = cat_filtered or products
                if not selected:
                    return "The live product catalogue currently lists no active products.", True
                lines = []
                for product in selected:
                    price_txt = (
                        format_money(product.price) if product.price is not None else "price not listed"
                    )
                    stock_txt = "in stock" if product.in_stock else "out of stock"
                    if product.in_stock and product.limited_stock:
                        stock_txt += " (limited stock)"
                    lines.append(f"- {product.name}: {price_txt}, {stock_txt}")
                return "According to the current live product catalogue:\n" + "\n".join(lines), True
            if stock_intent and not price_intent:
                # e.g. "What is in stock?" — show the live stock status catalogue-wide.
                if not snapshot.available:
                    return self._live_unavailable_answer(), False
                if not snapshot.products:
                    return "The live product catalogue currently lists no active products.", True
                lines = []
                for product in snapshot.products:
                    stock_txt = "in stock" if product.in_stock else "out of stock"
                    lines.append(f"- {product.name}: {stock_txt}")
                return "According to the current live product catalogue:\n" + "\n".join(lines), True

        return None

    @staticmethod
    def _benefit_answer(
        message: str,
        resolution: Resolution,
        documents: list[dict],
        matcher: ProductMatcher,
    ) -> Optional[str]:
        """Return a deterministic benefit answer from matching KB evidence."""
        if not resolution.products or not BENEFIT_INTENT_RE.search(message):
            return None
        for key in resolution.products:
            name = matcher.display_name(key)
            for item in documents:
                text = _sanitize_kb_document(item.get("document", ""))
                if not text or key not in matcher.match_keys(text):
                    continue
                if not re.search(
                    r"\b(?:benefit|benefits|help|helps|reduce|improve|control|"
                    r"support|nourish|cleanse|hydrate|brighten|soothe|formulated)\b",
                    text,
                    re.IGNORECASE,
                ):
                    continue
                return f"{name} is described in the store information as:\n{text}"
        return None

    # ---------- Retrieval / generation preparation ----------
    def _retrieve_with_retry(self, query: str) -> list[dict]:
        docs = retrieve(query, top_k=self.top_k)
        if docs:
            return docs
        metrics.inc("retrieval_retries")
        broader_top_k = max(self.top_k, 8)
        docs = retrieve(
            query,
            top_k=broader_top_k,
            distance_threshold=BROADER_DISTANCE_THRESHOLD,
            broader=True,
        )
        if not docs:
            metrics.inc("retrieval_empty")
        return docs

    def _prepare(self, request: ChatRequest) -> Prepared:
        session_id = request.session_id or str(uuid.uuid4())
        history = memory.get_history(session_id)

        conversational_reply = self._check_conversational_intent(request.message)
        if conversational_reply:
            return Prepared(
                session_id=session_id,
                kind="answer",
                answer=conversational_reply,
                sources_found=False,
                question=request.message,
            )

        out_of_scope_reply = self._check_out_of_scope_creative_request(request.message)
        if out_of_scope_reply:
            return Prepared(
                session_id=session_id,
                kind="answer",
                answer=out_of_scope_reply,
                sources_found=False,
                question=request.message,
            )

        snapshot = get_live_catalog()
        matcher = build_matcher(snapshot)

        if self._history_question(request.message):
            return Prepared(
                session_id=session_id,
                kind="answer",
                answer=self._answer_history_question(history, matcher),
                sources_found=False,
                question=request.message,
            )

        resolution = self._resolve_request(request.message, history, matcher)
        if resolution.clarify:
            return Prepared(
                session_id=session_id,
                kind="answer",
                answer=resolution.clarify,
                sources_found=False,
                question=request.message,
            )

        structured = self._structured_answer(request.message, resolution, snapshot, matcher)
        if structured is not None:
            answer, found = structured
            return Prepared(
                session_id=session_id,
                kind="answer",
                answer=answer,
                sources_found=found,
                question=request.message,
            )

        docs = self._retrieve_with_retry(resolution.query)
        if not docs:
            return Prepared(
                session_id=session_id,
                kind="answer",
                answer=self._fallback_answer(),
                sources_found=False,
                question=request.message,
            )

        benefit_answer = self._benefit_answer(
            request.message,
            resolution,
            docs,
            matcher,
        )
        if benefit_answer:
            return Prepared(
                session_id=session_id,
                kind="answer",
                answer=benefit_answer,
                sources_found=True,
                question=request.message,
            )

        live_block = self._build_live_block(snapshot, matcher, resolution.products, docs)
        context = _build_context(docs, live_block)
        return Prepared(
            session_id=session_id,
            kind="generate",
            question=request.message,
            context=context,
            history=history,
            sources_found=True,
            answer="",
        )

    @staticmethod
    def _finalize_answer(answer: str, sources_found: bool) -> Tuple[str, bool]:
        """Redact internals, guarantee the WhatsApp link on contact answers,
        and only keep sources_found when relevant evidence actually supports a
        non-refusal answer."""
        text = ensure_contact_whatsapp(redact_internal_ids(answer))
        found = bool(text and sources_found and not RAGService._answer_is_unavailable(text))
        return text, found

    # ---------- Public API ----------
    def ask(self, request: ChatRequest) -> ChatResponse:
        prepared = self._prepare(request)
        if prepared.kind == "answer":
            answer, found = self._finalize_answer(prepared.answer, prepared.sources_found)
            memory.add_message(prepared.session_id, "user", request.message)
            memory.add_message(prepared.session_id, "assistant", answer)
            return ChatResponse(
                answer=answer,
                sources_found=found,
                session_id=prepared.session_id,
            )

        try:
            answer = generate(
                question=prepared.question,
                context=prepared.context,
                history=prepared.history,
            )
        except IncompleteGenerationError as exc:
            metrics.inc("llm_failures")
            partial = redact_internal_ids(getattr(exc, "partial", "") or "")
            if partial:
                partial = ensure_contact_whatsapp(partial)
                answer = (
                    partial.rstrip()
                    + "\n\n[Response interrupted — this answer may be incomplete. Please try again.]"
                )
            else:
                answer = ensure_contact_whatsapp(
                    redact_internal_ids(self._friendly_error_answer())
                )
            return ChatResponse(
                answer=answer,
                sources_found=False,
                session_id=prepared.session_id,
            )
        except Exception:
            metrics.inc("llm_failures")
            answer = ensure_contact_whatsapp(
                redact_internal_ids(self._friendly_error_answer())
            )
            return ChatResponse(
                answer=answer,
                sources_found=False,
                session_id=prepared.session_id,
            )

        answer = redact_internal_ids(str(answer or "").strip())
        found = prepared.sources_found
        if not answer:
            answer = self._fallback_answer()
            found = False
        elif self._answer_is_unavailable(answer):
            found = False
        answer = ensure_contact_whatsapp(answer)
        found = bool(found and not self._answer_is_unavailable(answer))
        memory.add_message(prepared.session_id, "user", request.message)
        memory.add_message(prepared.session_id, "assistant", answer)
        return ChatResponse(answer=answer, sources_found=found, session_id=prepared.session_id)

    def stream(self, request: ChatRequest):
        """Yield chat events while preserving the existing conversation contract."""
        prepared = self._prepare(request)
        session_id = prepared.session_id

        if prepared.kind == "answer":
            answer, found = self._finalize_answer(prepared.answer, prepared.sources_found)
            yield from self._stream_complete(
                session_id, request.message, answer, found
            )
            return

        answer_parts: List[str] = []
        redactor = StreamRedactor()
        sent_meta = False

        def _token_events(piece: str):
            nonlocal sent_meta
            if not piece:
                return []
            events = []
            if not sent_meta:
                # Never advertise sourced=True before the final answer is known.
                events.append({"type": "meta", "session_id": session_id, "sources_found": False})
                sent_meta = True
            answer_parts.append(piece)
            events.append({"type": "token", "content": piece})
            return events

        def _contact_suffix_events():
            """If an interrupted partial answer already provided contact details,
            still emit the approved clickable WhatsApp link before the error."""
            partial = "".join(answer_parts)
            if not partial:
                return []
            stripped = partial.rstrip()
            finalized = ensure_contact_whatsapp(stripped)
            if finalized == stripped:
                return []
            return _token_events(finalized[len(stripped):])

        try:
            for token in generate_stream(
                question=prepared.question,
                context=prepared.context,
                history=prepared.history,
            ):
                if token is None:
                    continue
                token = str(token)
                if not token:
                    continue
                for event in _token_events(redactor.feed(token)):
                    yield event
            for event in _token_events(redactor.flush()):
                yield event

            answer = "".join(answer_parts)
            if not answer.strip():
                fallback, _ = self._finalize_answer(self._fallback_answer(), False)
                for event in _token_events(fallback):
                    yield event
                if not sent_meta:
                    yield {"type": "meta", "session_id": session_id, "sources_found": False}
                memory.add_message(session_id, "user", request.message)
                memory.add_message(session_id, "assistant", fallback)
                yield {"type": "done"}
                return

            streamed = answer.rstrip()
            finalized = ensure_contact_whatsapp(streamed)
            if finalized != streamed:
                suffix = finalized[len(streamed):]
                for event in _token_events(suffix):
                    yield event
                answer = finalized
            else:
                answer = streamed

            answer = answer.strip()
            found = bool(prepared.sources_found and not self._answer_is_unavailable(answer))
            if found:
                yield {"type": "meta", "session_id": session_id, "sources_found": True}
            memory.add_message(session_id, "user", request.message)
            memory.add_message(session_id, "assistant", answer)
            yield {"type": "done"}
        except IncompleteGenerationError:
            metrics.inc("llm_failures")
            # Release any text held back only to guard against a split ID so an
            # interrupted stream never loses already-generated valid text.
            for event in _token_events(redactor.flush()):
                yield event
            if not sent_meta:
                yield {"type": "meta", "session_id": session_id, "sources_found": False}
            for event in _contact_suffix_events():
                yield event
            if answer_parts:
                yield {
                    "type": "error",
                    "content": "The response was interrupted and may be incomplete. Please try again.",
                }
            else:
                yield {
                    "type": "error",
                    "content": ensure_contact_whatsapp(
                        redact_internal_ids(self._friendly_error_answer())
                    ),
                }
        except Exception:
            metrics.inc("llm_failures")
            for event in _token_events(redactor.flush()):
                yield event
            if not sent_meta:
                yield {"type": "meta", "session_id": session_id, "sources_found": False}
            for event in _contact_suffix_events():
                yield event
            yield {
                "type": "error",
                "content": ensure_contact_whatsapp(
                    redact_internal_ids(self._friendly_error_answer())
                ),
            }

    def _stream_complete(self, session_id: str, question: str, answer: str, sources_found: bool):
        memory.add_message(session_id, "user", question)
        memory.add_message(session_id, "assistant", answer)
        yield {"type": "meta", "session_id": session_id, "sources_found": sources_found}
        yield {"type": "token", "content": answer}
        yield {"type": "done"}

    def reset_session(self, session_id: str) -> None:
        memory.clear(session_id)


rag_service = RAGService()
