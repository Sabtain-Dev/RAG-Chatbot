"""
Catalogue and live-product facts (B1/B4/B5).

- MongoDB `Lume_Luxe.sellerproducts` (active only) is authoritative for the
  current price, original price, discount and stock/availability.
- The knowledge base (ChromaDB / cleaned text) is authoritative for product
  descriptions, benefits and education.
- Product names/aliases are derived from the live catalogue and the knowledge
  base, so contextual follow-ups work catalogue-wide (not a hardcoded subset).
"""
from __future__ import annotations

import re
import threading
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from app.core.config import MONGO_TIMEOUT_MS, MONGO_URI, PROJECT_ROOT

BRAND_PREFIX_RE = re.compile(r"^(?:lumeluxe|lume\s+luxe|lume)\s+", re.IGNORECASE)
PRODUCT_LINE_RE = re.compile(r"^PRODUCT:\s*(.+)$", re.MULTILINE)
BOLD_PHRASE_RE = re.compile(r"\*\*([^*\n]{2,80})\*\*")
LUME_PHRASE_RE = re.compile(r"Lume\s*Luxe\s+[A-Z][A-Za-z'&-]*(?:\s+[A-Z][A-Za-z'&-]*){0,3}")

_MONGO_LOCK = threading.Lock()
_MONGO_CLIENT = None
_KB_LOCK = threading.Lock()
_KB_CACHE: Optional[Dict[str, List[str]]] = None


def _singularize(token: str) -> str:
    if len(token) > 3 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 3 and token.endswith(("ses", "xes", "zes", "ches", "shes")):
        return token[:-2]
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def normalize_text(text: str) -> str:
    """Lowercase, NFKC-normalize, strip punctuation and simple plurals."""
    text = unicodedata.normalize("NFKC", str(text or "")).lower()
    tokens = re.findall(r"[a-z0-9]+", text)
    return " ".join(_singularize(t) for t in tokens if t)


def _strip_brand(normalized_name: str) -> str:
    stripped = BRAND_PREFIX_RE.sub("", normalized_name).strip()
    return stripped or normalized_name


def _format_decimal(value) -> Optional[Decimal]:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def format_money(value: Optional[Decimal]) -> str:
    if value is None:
        return ""
    value = Decimal(value)
    if value == value.to_integral_value():
        return f"Rs.{int(value):,}"
    return f"Rs.{value:,.2f}"


@dataclass(frozen=True)
class LiveProduct:
    key: str
    name: str
    price: Optional[Decimal]
    original_price: Optional[Decimal]
    discount_percent: Optional[Decimal]
    stock: int
    in_stock: bool
    category: str
    limited_stock: bool = False
    updated_at: Optional[str] = None


@dataclass(frozen=True)
class CatalogSnapshot:
    available: bool
    products: Tuple[LiveProduct, ...]
    checked_at: float
    error: Optional[str] = None

    def by_key(self) -> Dict[str, LiveProduct]:
        return {p.key: p for p in self.products}


@dataclass
class ProductEntity:
    key: str
    name: str
    category: str
    live: Optional[LiveProduct] = None
    aliases: set = field(default_factory=set)

    @property
    def display_name(self) -> str:
        return self.live.name if self.live else self.name


@dataclass(frozen=True)
class ProductMatch:
    alias: str
    keys: Tuple[str, ...]
    start: int


def _get_mongo_client():
    global _MONGO_CLIENT
    if not MONGO_URI:
        return None
    with _MONGO_LOCK:
        if _MONGO_CLIENT is None:
            from pymongo import MongoClient

            _MONGO_CLIENT = MongoClient(
                MONGO_URI,
                serverSelectionTimeoutMS=MONGO_TIMEOUT_MS,
                connectTimeoutMS=MONGO_TIMEOUT_MS,
                socketTimeoutMS=MONGO_TIMEOUT_MS + 2000,
                maxPoolSize=5,
                retryWrites=False,
            )
        return _MONGO_CLIENT


def _query_mongo() -> CatalogSnapshot:
    client = _get_mongo_client()
    if client is None:
        return CatalogSnapshot(available=False, products=(), checked_at=time.time(), error="not_configured")
    db = client["Lume_Luxe"]
    category_names: Dict[str, str] = {}
    try:
        for cat in db["categories"].find({"isActive": True}, {"name": 1, "nameKey": 1}):
            raw = cat.get("nameKey") or cat.get("name") or ""
            category_names[str(cat["_id"])] = str(raw).replace("_", " ").title()
    except Exception:
        category_names = {}

    products: List[LiveProduct] = []
    seen = set()
    for doc in db["sellerproducts"].find({"isActive": True}).sort("title", 1):
        raw_title = doc.get("title")
        if not raw_title:
            continue
        name = unicodedata.normalize("NFKC", str(raw_title)).strip()
        key = normalize_text(name)
        if not key or key in seen:
            continue
        seen.add(key)

        raw_price = doc.get("price")
        raw_final = doc.get("finalPrice")
        price = _format_decimal(raw_final if raw_final is not None else raw_price)
        original = _format_decimal(raw_price)
        if original is not None and price is not None and original == price:
            original = None
        discount = _format_decimal(doc.get("discount"))
        try:
            stock = int(doc.get("stock") or 0)
        except (TypeError, ValueError):
            stock = 0
        cat_id = str(doc.get("category") or "")
        category = category_names.get(cat_id, "General")
        updated = doc.get("updatedAt")
        updated_iso = updated.isoformat() if hasattr(updated, "isoformat") else None
        products.append(
            LiveProduct(
                key=key,
                name=name,
                price=price,
                original_price=original,
                discount_percent=discount,
                stock=stock,
                in_stock=stock > 0,
                category=category,
                limited_stock=bool(doc.get("limitedStock")),
                updated_at=updated_iso,
            )
        )
    return CatalogSnapshot(available=True, products=tuple(products), checked_at=time.time())


def get_live_catalog() -> CatalogSnapshot:
    """Read the live catalogue from MongoDB. Never raises.

    One bounded retry covers transient Atlas/server-selection latency; current
    price/stock are still read live on every call (no catalogue caching).
    """
    last_error = "unavailable"
    for attempt in range(2):
        try:
            return _query_mongo()
        except Exception as exc:  # network/auth/timeout - no details exposed to customers
            last_error = type(exc).__name__
            if attempt == 0:
                time.sleep(0.25)
    return CatalogSnapshot(
        available=False,
        products=(),
        checked_at=time.time(),
        error=last_error,
    )


def _extract_product_kb_candidates() -> Dict[str, List[str]]:
    """Collect product names/alias candidates from KB text or Chroma metadata."""
    global _KB_CACHE
    if _KB_CACHE is not None:
        return _KB_CACHE
    with _KB_LOCK:
        if _KB_CACHE is not None:
            return _KB_CACHE
        strict_names: List[str] = []
        extra_phrases: List[str] = []
        seen_strict = set()
        seen_extra = set()

        def add_strict(raw: str) -> None:
            cleaned = " ".join(unicodedata.normalize("NFKC", str(raw or "")).split())
            norm = normalize_text(cleaned)
            if len(norm) < 2 or norm in seen_strict:
                return
            # Reject junk / boilerplate names.
            if len(norm.split()) > 8:
                return
            seen_strict.add(norm)
            strict_names.append(cleaned)

        bad_alias_words = {
            "price", "prices", "rs", "pkr", "stock", "off", "discount", "review",
            "reveal", "enriched", "refresh", "haircare", "skincare", "page", "source",
            "url", "skip", "content", "search", "cart", "home", "contact", "formula",
        }

        def add_extra(raw: str) -> None:
            cleaned = " ".join(unicodedata.normalize("NFKC", str(raw or "")).split())
            norm = normalize_text(cleaned)
            if len(norm) < 3 or norm in seen_extra:
                return
            tokens = norm.split()
            if len(tokens) > 5:
                return
            if any(tok in bad_alias_words for tok in tokens):
                return
            brand_tokens = sum(1 for tok in tokens if tok in {"lume", "luxe", "lumeluxe"})
            if brand_tokens > 2:
                return
            seen_extra.add(norm)
            extra_phrases.append(cleaned)

        cleaned_dir = PROJECT_ROOT / "data" / "cleaned"
        if cleaned_dir.exists():
            for path in sorted(cleaned_dir.glob("*.txt")):
                if path.name != "products.txt" and not path.name.startswith("product_"):
                    continue
                try:
                    text = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                for m in PRODUCT_LINE_RE.finditer(text):
                    add_strict(m.group(1))
                for m in BOLD_PHRASE_RE.finditer(text):
                    phrase = m.group(1).strip()
                    if normalize_text(phrase):
                        add_extra(phrase)
                for m in LUME_PHRASE_RE.finditer(text):
                    add_extra(m.group(0))
                if path.name != "products.txt":
                    # Product detail pages include the product title near the top.
                    body = text.split("=" * 50, 1)[-1]
                    lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
                    if lines:
                        head = lines[0]
                        # Keep only a short title-like prefix before site chrome.
                        for candidate in re.findall(r"Lume\s*Luxe\s+[A-Z][A-Za-z'&-]*(?:\s+[A-Z][A-Za-z'&-]*){0,3}", head):
                            add_extra(candidate)
        else:
            # Deployed containers may not include data/cleaned; use Chroma docs.
            try:
                from app.rag.vectordb import collection

                data = collection.get(include=["metadatas", "documents"])
                metas = data.get("metadatas") or []
                docs = data.get("documents") or []
                for meta, doc in zip(metas, docs):
                    meta = meta or {}
                    name = meta.get("product_name")
                    if name and normalize_text(name) not in ("", "unknown"):
                        add_strict(name)
                    text = str(doc or "")
                    for m in PRODUCT_LINE_RE.finditer(text):
                        add_strict(m.group(1))
                    for m in BOLD_PHRASE_RE.finditer(text):
                        add_extra(m.group(1))
                    for m in LUME_PHRASE_RE.finditer(text):
                        add_extra(m.group(0))
            except Exception:
                pass

        _KB_CACHE = {"strict": strict_names, "extra": extra_phrases}
        return _KB_CACHE


def clear_kb_cache() -> None:
    global _KB_CACHE
    with _KB_LOCK:
        _KB_CACHE = None


def _phrase_contains(normalized_phrase: str, alias: str) -> bool:
    if not alias:
        return False
    return f" {alias} " in f" {normalized_phrase} "


def _head_token(normalized_name: str) -> str:
    parts = normalized_name.split()
    return parts[-1] if parts else ""


class ProductMatcher:
    """Catalogue-wide product name/alias matcher derived from live + KB data."""

    def __init__(self, entities: Sequence[ProductEntity]):
        self.entities: List[ProductEntity] = list(entities)
        self.by_key: Dict[str, ProductEntity] = {e.key: e for e in entities}
        self._alias_map: Dict[str, List[str]] = {}
        for entity in entities:
            for alias in entity.aliases:
                alias = normalize_text(alias)
                if not alias:
                    continue
                self._alias_map.setdefault(alias, [])
                if entity.key not in self._alias_map[alias]:
                    self._alias_map[alias].append(entity.key)
        self._sorted_aliases: List[Tuple[str, Tuple[str, ...]]] = sorted(
            ((alias, tuple(keys)) for alias, keys in self._alias_map.items()),
            key=lambda item: (-len(item[0]), -len(item[0].split()), item[0]),
        )

    def find_matches(self, text: str) -> List[ProductMatch]:
        normalized = normalize_text(text)
        if not normalized:
            return []
        occupied: List[Tuple[int, int]] = []
        raw_matches: List[ProductMatch] = []
        for alias, keys in self._sorted_aliases:
            pattern = re.compile(r"(?<![a-z0-9])" + re.escape(alias) + r"(?![a-z0-9])")
            for m in pattern.finditer(normalized):
                start, end = m.span()
                if any(start < o_end and end > o_start for o_start, o_end in occupied):
                    continue
                occupied.append((start, end))
                raw_matches.append(ProductMatch(alias=alias, keys=keys, start=start))
        raw_matches.sort(key=lambda m: (m.start, -len(m.alias)))
        return raw_matches

    def match_keys(self, text: str) -> List[str]:
        keys: List[str] = []
        for match in self.find_matches(text):
            for key in match.keys:
                if key not in keys:
                    keys.append(key)
        return keys

    def has_ambiguous_match(self, text: str) -> bool:
        return any(len(m.keys) > 1 for m in self.find_matches(text))

    def display_name(self, key: str) -> str:
        entity = self.by_key.get(key)
        return entity.display_name if entity else key


def build_matcher(snapshot: CatalogSnapshot) -> ProductMatcher:
    live_by_key = {p.key: p for p in snapshot.products}
    entities: List[ProductEntity] = []
    kb_candidates = _extract_product_kb_candidates()

    # 1) Live catalogue entities (MongoDB active products).
    for product in sorted(snapshot.products, key=lambda p: p.name.lower()):
        stripped = _strip_brand(product.key)
        aliases = {product.key, stripped}
        if product.category and product.category.lower() != "general":
            # Category terms are not product aliases; keep only product names.
            pass
        entities.append(
            ProductEntity(
                key=product.key,
                name=product.name,
                category=product.category,
                live=product,
                aliases=aliases,
            )
        )

    def find_entity_for_phrase(normalized_phrase: str) -> Optional[ProductEntity]:
        # Exact key / alias containment, longest alias first.
        contained: List[Tuple[int, ProductEntity]] = []
        for entity in entities:
            for alias in entity.aliases:
                if _phrase_contains(normalized_phrase, alias):
                    contained.append((len(alias), entity))
                    break
        if contained:
            contained.sort(key=lambda item: -item[0])
            top_len = contained[0][0]
            top = [e for length, e in contained if length == top_len]
            if len({e.key for e in top}) == 1:
                return top[0]
            return None
        # Unique head noun mapping (e.g. "Whitening Cream" -> "Beauty Cream").
        head = _head_token(normalized_phrase)
        if head:
            matches = [e for e in entities if _head_token(_strip_brand(normalize_text(e.name))) == head]
            if len(matches) == 1:
                return matches[0]
        return None

    # 2) Strict KB product names: map to live entities or add KB-only entities.
    for raw_name in kb_candidates["strict"]:
        normalized = normalize_text(raw_name)
        if not normalized:
            continue
        if any(normalized == e.key or normalized in e.aliases for e in entities):
            entity = next(e for e in entities if normalized == e.key or normalized in e.aliases)
            entity.aliases.add(normalized)
            continue
        entity = find_entity_for_phrase(normalized)
        if entity is not None:
            entity.aliases.add(normalized)
            stripped = _strip_brand(normalized)
            if stripped:
                entity.aliases.add(stripped)
            continue
        # KB-only product (not in the active live catalogue).
        name = raw_name.strip()
        if len(name) > 80:
            continue
        kb_entity = ProductEntity(
            key=f"kb:{normalized}",
            name=name,
            category="General",
            live=None,
            aliases={normalized, _strip_brand(normalized)},
        )
        entities.append(kb_entity)

    # 3) Extra phrases from KB descriptions (aliases only; never new products).
    for raw_phrase in kb_candidates["extra"]:
        normalized = normalize_text(raw_phrase)
        if not normalized:
            continue
        entity = find_entity_for_phrase(normalized)
        if entity is not None:
            entity.aliases.add(normalized)

    # 4) Head-noun aliases (e.g. "cream"). If several products share the head
    # noun, the alias stays ambiguous (multiple keys) so the resolver asks a
    # clarifying question instead of guessing.
    head_counts = Counter(
        _head_token(_strip_brand(normalize_text(e.name))) for e in entities
    )
    for entity in entities:
        base = _strip_brand(normalize_text(entity.name))
        head = _head_token(base)
        if head and len(head) >= 3 and head_counts[head] >= 1:
            entity.aliases.add(head)

    # Clean aliases: normalized, non-empty, sensible length.
    for entity in entities:
        cleaned = set()
        for alias in entity.aliases:
            alias = normalize_text(alias)
            if len(alias) >= 2 and len(alias.split()) <= 10:
                cleaned.add(alias)
        cleaned.add(normalize_text(entity.name))
        entity.aliases = cleaned

    # Live keys must remain canonical even if a KB name matched them.
    for entity in entities:
        if entity.key in live_by_key:
            entity.live = live_by_key[entity.key]
    return ProductMatcher(entities)