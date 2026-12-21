"""Build, validate and stage LumeLuxe knowledge-base updates.

Hybrid KB workflow (owner decision B6 / E1):

  1. stage           -> build a proposed cleaned KB in a NEW staging folder.
                        Live `data/cleaned` and `chroma_db` are never touched.
  2. validate        -> schema, dedupe, metadata, stale price/stock and
                        source-integrity checks against the staging folder.
  3. index-staged    -> build a separate Chroma collection/directory for
                        isolated retrieval validation (never the live path).
  4. verify-staged   -> run retrieval smoke checks against the isolated index.
  5. apply           -> HUMAN-APPROVAL GATED. Requires --approved-by and
                        --confirm-apply, backs up live data first, then
                        promotes staged docs and reindexes.
  6. rollback        -> HUMAN-APPROVAL GATED restore from a backup folder.

MongoDB `sellerproducts` (active only) is the source of truth for current
products, prices and stock at answer time. KB entries intentionally contain
no price/stock lines; runtime enriches responses with live MongoDB data.
"""
from __future__ import annotations

import argparse
import copy
import gc
import hashlib
import json
import os
import re
import shutil
import sys
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

DEFAULT_SOURCE_DIR = PROJECT_ROOT / "data" / "cleaned"
DEFAULT_STAGING_ROOT = PROJECT_ROOT / "data" / "staging"
LIVE_CHROMA_DIR = PROJECT_ROOT / "chroma_db"
LIVE_CLEANED_DIR = PROJECT_ROOT / "data" / "cleaned"
COLLECTION_NAME = "lumeluxe_knowledge"
STAGED_COLLECTION_NAME = "lumeluxe_knowledge_staged"
MIN_DOC_CHARS = 150

PRODUCT_LINE_RE = re.compile(r"^PRODUCT:\s*(.+)$", re.MULTILINE)
CATEGORY_LINE_RE = re.compile(r"^Category:\s*(.+)$", re.MULTILINE)
DESCRIPTION_LINE_RE = re.compile(r"^Description:\s*(.+)$", re.MULTILINE | re.DOTALL)
PRICE_LINE_RE = re.compile(
    r"^\s*(?:Price|Original Price|Availability)\s*:.*$", re.IGNORECASE | re.MULTILINE
)
PRICE_TOKEN_RE = re.compile(r"(?:Rs\.?|PKR|₨|\$)\s*[\d,]+(?:\.\d+)?", re.IGNORECASE)
STOCK_TOKEN_RE = re.compile(r"\b(?:In Stock|Out of Stock)\b", re.IGNORECASE)
OFFER_TOKEN_RE = re.compile(r"\b\d+(?:\.\d+)?%\s*OFF\b", re.IGNORECASE)
MOJIBAKE_PATTERNS = ["\ufffd", "â€™", "â€˜", "â€œ", "â€\x9d", "â€“", "â€”", "â€¦", "Ã©"]
FORBIDDEN_STAGED_PATTERNS = {
    "stale_price_rs": re.compile(r"\bRs\.?\s*\d", re.IGNORECASE),
    "stale_price_pkr": re.compile(r"\bPKR\s*\d", re.IGNORECASE),
    "stale_price_dollar": re.compile(r"\$\s*\d"),
    "stale_stock": re.compile(r"\b(?:In Stock|Out of Stock)\b", re.IGNORECASE),
    "stale_offer": re.compile(r"\b\d+(?:\.\d+)?%\s*OFF\b", re.IGNORECASE),
    "mojibake": re.compile(r"\ufffd|â€|Ã©"),
}


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def sha256_tree(
    root: Path, exts: Optional[Tuple[str, ...]] = (".txt",)
) -> Dict[str, str]:
    result: Dict[str, str] = {}
    if not root.exists():
        return result
    for path in sorted(root.rglob("*")):
        if path.is_file() and (exts is None or path.suffix.lower() in exts):
            result[str(path.relative_to(root)).replace("\\", "/")] = sha256_file(path)
    return result


def normalize_unicode(text: str) -> str:
    return unicodedata.normalize("NFKC", str(text or ""))


def clean_source_text(text: str) -> str:
    """Repair common mojibake artifacts and normalize whitespace."""
    text = normalize_unicode(text)
    replacements = {
        "\ufffd": "'",
        "â€™": "'",
        "â€˜": "'",
        "â€œ": '"',
        "â€\x9d": '"',
        "â€“": "-",
        "â€”": "-",
        "â€¦": "...",
        "Ã©": "é",
    }
    for bad, good in replacements.items():
        text = text.replace(bad, good)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def strip_stale_commercial_signals(text: str) -> str:
    """Remove stale price/stock offers from staged KB text (B4/B5)."""
    cleaned = PRICE_LINE_RE.sub("", text)
    cleaned = PRICE_TOKEN_RE.sub("[price omitted]", cleaned)
    cleaned = STOCK_TOKEN_RE.sub("[availability omitted]", cleaned)
    cleaned = OFFER_TOKEN_RE.sub("[offer omitted]", cleaned)
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def extract_english_description(raw_description: str) -> str:
    """Keep predominantly English paragraphs; descriptions are bilingual."""
    paragraphs = [
        p.strip()
        for p in normalize_unicode(raw_description).replace("\r\n", "\n").split("\n")
        if p.strip()
    ]
    english = []
    for p in paragraphs:
        latin = len(re.findall(r"[A-Za-z]", p))
        if latin > len(p) * 0.3:
            english.append(p)
    return clean_source_text(" ".join(english) if english else raw_description)


def infer_category(name: str) -> str:
    rules = [
        (re.compile(r"soap", re.IGNORECASE), "Herbal Soap"),
        (re.compile(r"shampoo|hair oil|\bhair\b", re.IGNORECASE), "Haircare"),
        (re.compile(r"serum|cream|lotion|moistur", re.IGNORECASE), "Skincare"),
        (re.compile(r"bundle|gala", re.IGNORECASE), "Bundle"),
    ]
    for pattern, label in rules:
        if pattern.search(name):
            return label
    return "General"


def _mongo_snapshot() -> Tuple[List[dict], Dict[str, str]]:
    """Read active products + category names from MongoDB (read-only)."""
    try:
        from dotenv import dotenv_values, load_dotenv
    except Exception:  # pragma: no cover
        dotenv_values = None
        load_dotenv = None

    if load_dotenv is not None:
        load_dotenv(dotenv_path=PROJECT_ROOT / ".env")
    mongo_uri = os.environ.get("MONGO_URI")
    if not mongo_uri and dotenv_values is not None:
        vals = dotenv_values(PROJECT_ROOT / ".env")
        mongo_uri = vals.get("MONGO_URI")
    if not mongo_uri:
        raise RuntimeError("MONGO_URI is not configured; live catalogue is required to stage KB products.")

    from pymongo import MongoClient

    timeout_ms = int(os.environ.get("MONGO_TIMEOUT_MS", "6000"))
    client = MongoClient(
        mongo_uri,
        serverSelectionTimeoutMS=timeout_ms,
        connectTimeoutMS=timeout_ms,
        socketTimeoutMS=timeout_ms + 2000,
        retryWrites=False,
    )
    db = client["Lume_Luxe"]
    category_names: Dict[str, str] = {}
    try:
        for cat in db["categories"].find({"isActive": True}, {"name": 1, "nameKey": 1}):
            raw = cat.get("nameKey") or cat.get("name") or ""
            category_names[str(cat["_id"])] = clamp_category(str(raw).replace("_", " ").title())
    except Exception:
        category_names = {}

    products: List[dict] = []
    for doc in db["sellerproducts"].find({"isActive": True}).sort("title", 1):
        raw_title = normalize_unicode(doc.get("title") or "").strip()
        if not raw_title:
            continue
        category = category_names.get(str(doc.get("category") or ""))
        if not category:
            category = infer_category(raw_title)
        products.append(
            {
                "name": raw_title,
                "category": category,
                "description": extract_english_description(doc.get("description") or ""),
                "tags": [
                    label
                    for flag, label in (
                        ("trending", "Trending"),
                        ("NewArrival", "New Arrival"),
                        ("limitedStock", "Limited Stock"),
                    )
                    if doc.get(flag)
                ],
            }
        )
    return products, category_names


def clamp_category(value: str) -> str:
    return " ".join(str(value or "General").split()) or "General"


def build_product_entry(product: dict) -> str:
    lines = [
        f"PRODUCT: {product['name']}",
        f"Category: {product['category']}",
    ]
    if product.get("tags"):
        lines.append(f"Tags: {', '.join(product['tags'])}")
    description = clean_source_text(product.get("description") or "")
    if description:
        lines.append(f"Description:\n{description}")
    return "\n".join(lines)


def parse_product_entries(text: str) -> List[dict]:
    """Parse the PRODUCT blocks from products.txt."""
    cleaned = clean_source_text(text)
    # Strip optional source header.
    if "Source URL:" in cleaned and "=" * 50 in cleaned:
        cleaned = cleaned.split("=" * 50, 1)[-1].strip()
    entries = []
    for match in re.finditer(r"(?ms)^PRODUCT:\s*(.+?)\n(.*?)(?=^PRODUCT:|\Z)", cleaned):
        name = match.group(1).strip()
        body = match.group(2)
        cat_match = CATEGORY_LINE_RE.search(body)
        desc = ""
        desc_idx = body.find("Description:")
        if desc_idx != -1:
            desc = body[desc_idx + len("Description:") :].strip()
        entries.append(
            {
                "name": name,
                "category": cat_match.group(1).strip() if cat_match else "General",
                "description": desc,
                "raw": match.group(0).strip(),
            }
        )
    return entries


def chunk_product_entry(entry: dict, source_name: str = "products") -> List[Tuple[str, dict]]:
    """Split one product entry into metadata-consistent chunks."""
    from app.rag.chunker import split_text_smart

    header = f"PRODUCT: {entry['name']}\nCategory: {entry['category']}"
    description = entry.get("description") or ""
    desc_chunks = split_text_smart(description) if description else []
    if not desc_chunks:
        desc_chunks = [description or entry.get("raw") or ""]
    chunks: List[Tuple[str, dict]] = []
    for idx, chunk in enumerate(desc_chunks):
        chunk = chunk.strip()
        if not chunk:
            continue
        document = f"Page: Products\n{header}\n{chunk}"
        meta = {
            "source": "product",
            "product_name": entry["name"],
            "category": entry["category"],
            "url": "",
            "chunk_index": idx,
        }
        chunks.append((document, meta))
    return chunks


def chunk_page_document(source_name: str, text: str) -> List[Tuple[str, dict]]:
    from app.rag.chunker import split_text_smart

    label = source_name.replace("_", " ").title()
    chunks = split_text_smart(text)
    result: List[Tuple[str, dict]] = []
    for idx, chunk in enumerate(chunks):
        chunk = chunk.strip()
        if not chunk:
            continue
        document = f"Page: {label}\n{chunk}"
        meta = {"source": "page", "page": source_name, "chunk_index": idx}
        result.append((document, meta))
    return result


def chunk_plan_from_dir(cleaned_dir: Path) -> List[Tuple[str, dict, str]]:
    """Return deterministic (id, metadata, document) tuples without embedding."""
    cleaned_dir = Path(cleaned_dir)
    plan: List[Tuple[str, dict, str]] = []
    seen_ids = set()
    for path in sorted(cleaned_dir.glob("*.txt")):
        source_name = path.stem
        text = clean_source_text(path.read_text(encoding="utf-8"))
        if source_name == "products":
            entries = parse_product_entries(text)
            for entry in entries:
                for i, (doc, meta) in enumerate(chunk_product_entry(entry, source_name)):
                    chunk_id = f"products_{_slug(entry['name'])}_chunk_{i}"
                    if chunk_id in seen_ids:
                        raise ValueError(f"Duplicate chunk id generated: {chunk_id}")
                    seen_ids.add(chunk_id)
                    plan.append((chunk_id, meta, doc))
            continue
        if len(text) < MIN_DOC_CHARS:
            continue
        for i, (doc, meta) in enumerate(chunk_page_document(source_name, text)):
            chunk_id = f"{source_name}_chunk_{i}"
            if chunk_id in seen_ids:
                raise ValueError(f"Duplicate chunk id generated: {chunk_id}")
            seen_ids.add(chunk_id)
            plan.append((chunk_id, meta, doc))
    return plan


def _default_embed_documents(texts: List[str]) -> List[List[float]]:
    from app.rag.embeddings import create_embeddings

    return create_embeddings(texts)


def _default_embed_queries(texts: List[str]) -> List[List[float]]:
    from app.rag.embeddings import create_embeddings

    return create_embeddings(texts, is_query=True)


def _embed_documents(texts: List[str], embed_fn: Optional[Callable] = None) -> List[List[float]]:
    if not texts:
        return []
    fn = embed_fn or _default_embed_documents
    embeddings = fn(texts)
    return [list(map(float, emb)) for emb in embeddings]


def _embed_query(text: str, embed_fn: Optional[Callable] = None) -> List[List[float]]:
    if embed_fn is not None:
        return [list(map(float, emb)) for emb in embed_fn([text])]
    return _default_embed_queries([text])


def build_chunks_from_dir(
    cleaned_dir: Path, embed_fn: Optional[Callable] = None
) -> List[Tuple[str, List[float], dict, str]]:
    """Return (id, embedding, metadata, document) tuples for a cleaned dir."""
    plan = chunk_plan_from_dir(cleaned_dir)
    if not plan:
        return []
    embeddings = _embed_documents([doc for _, _, doc in plan], embed_fn)
    return [
        (chunk_id, embedding, meta, doc)
        for (chunk_id, meta, doc), embedding in zip(plan, embeddings)
    ]


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", normalize_unicode(value).lower()).strip("_") or "item"


def write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


# --------------------------------------------------------------------------
# stage
# --------------------------------------------------------------------------
def stage_kb(
    source_dir: Path,
    staged_dir: Path,
    run_id: Optional[str] = None,
    products_snapshot: Optional[Tuple[List[dict], Dict[str, str]]] = None,
    products_provider: Optional[Callable[[], Tuple[List[dict], Dict[str, str]]]] = None,
) -> dict:
    source_dir = Path(source_dir)
    staged_dir = Path(staged_dir)
    if staged_dir.exists() and any(staged_dir.iterdir()):
        raise FileExistsError(f"Staging directory must be new or empty: {staged_dir}")
    if staged_dir.resolve() == source_dir.resolve():
        raise ValueError("Staging directory must not be the live cleaned directory.")
    staged_dir.mkdir(parents=True, exist_ok=True)
    run_id = run_id or datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%SZ")

    source_hashes = sha256_tree(source_dir)
    if not source_hashes:
        raise FileNotFoundError(f"No source .txt files found in {source_dir}")

    if products_provider is not None:
        raw_products, raw_categories = products_provider()
    elif products_snapshot is not None:
        raw_products, raw_categories = products_snapshot
    else:
        raw_products, raw_categories = _mongo_snapshot()
    live_products = copy.deepcopy(list(raw_products or []))
    category_names = copy.deepcopy(dict(raw_categories or {}))
    if not live_products:
        raise RuntimeError("MongoDB returned no active products; refusing to stage an empty catalogue.")

    products: List[dict] = []
    seen_names = set()
    duplicates: List[dict] = []
    for product in live_products:
        key = normalize_unicode(product["name"]).lower().strip()
        if key in seen_names:
            duplicates.append({"name": product["name"], "reason": "duplicate live product name"})
            continue
        seen_names.add(key)
        if product.get("description"):
            product["description"] = strip_stale_commercial_signals(product["description"])
        products.append(product)

    # Canonical products.txt (prices/stock omitted; live Mongo is authoritative).
    header = "Source URL: internal://mongodb/sellerproducts\n" + "=" * 50 + "\n\n"
    entries = [build_product_entry(p) for p in products]
    products_text = header + "\n\n".join(entries)
    staged_files = {"products.txt": products_text}

    excluded: List[dict] = []
    for path in sorted(source_dir.glob("*.txt")):
        name = path.name
        if name == "products.txt":
            continue
        if name.startswith("product_"):
            # Detail pages duplicate the live product descriptions; keep them
            # as source evidence only. They are not re-indexed as page chunks.
            excluded.append(
                {
                    "source": name,
                    "reason": "duplicate of live product entry in products.txt",
                    "sha256": source_hashes.get(name),
                }
            )
            continue
        raw = path.read_text(encoding="utf-8", errors="replace")
        cleaned = strip_stale_commercial_signals(clean_source_text(raw))
        if len(cleaned) < MIN_DOC_CHARS:
            excluded.append(
                {
                    "source": name,
                    "reason": "too short after sanitization",
                    "sha256": source_hashes.get(name),
                }
            )
            continue
        staged_files[name] = cleaned

    # Exact duplicate staged documents are dropped with a record.
    final_files: Dict[str, str] = {}
    seen_docs = {}
    for name, text in staged_files.items():
        if name == "products.txt":
            final_files[name] = text
            continue
        digest = sha256_bytes(normalize_unicode(text).strip().encode("utf-8"))
        if digest in seen_docs:
            excluded.append({"source": name, "reason": f"duplicate of {seen_docs[digest]}"})
            continue
        seen_docs[digest] = name
        final_files[name] = text

    for name, text in final_files.items():
        (staged_dir / name).write_text(text, encoding="utf-8")

    staged_hashes = {name: sha256_file(staged_dir / name) for name in sorted(final_files)}
    payload = {
        "run_id": run_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "staged_pending_validation_and_human_approval",
        "live_kb_modified": False,
        "source_dir": str(source_dir),
        "staged_dir": str(staged_dir),
        "source_sha256": source_hashes,
        "staged_sha256": staged_hashes,
        "live_products": [
            {"name": p["name"], "category": p["category"]} for p in products
        ],
        "category_names": category_names,
        "excluded_sources": excluded,
        "duplicates": duplicates,
        "notes": [
            "Current prices, original prices, discounts and stock are deliberately omitted from staged KB text.",
            "MongoDB Lume_Luxe.sellerproducts is queried at answer time for live commercial facts.",
            "Live data/cleaned and chroma_db were not modified by this stage step.",
        ],
    }
    write_json(staged_dir / "manifest.json", payload)
    return payload


# --------------------------------------------------------------------------
# validate
# --------------------------------------------------------------------------
def validate_staged(staged_dir: Path) -> dict:
    staged_dir = Path(staged_dir)
    manifest_path = staged_dir / "manifest.json"
    errors: List[str] = []
    warnings: List[str] = []
    checks: Dict[str, object] = {}

    if not manifest_path.exists():
        return {"status": "FAIL", "errors": ["manifest.json missing"], "checks": checks}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    checks["live_kb_modified_manifest"] = manifest.get("live_kb_modified") is False

    # 1) Hash integrity of staged files and unchanged live source files.
    staged_hashes = sha256_tree(staged_dir)
    expected_hashes = manifest.get("staged_sha256", {})
    if staged_hashes != expected_hashes:
        errors.append("staged file hashes do not match manifest")
    checks["staged_hashes_match"] = staged_hashes == expected_hashes

    source_dir = Path(manifest.get("source_dir", ""))
    source_hashes = manifest.get("source_sha256", {})
    live_unchanged = sha256_tree(source_dir) == source_hashes if source_dir.exists() else False
    if not live_unchanged:
        warnings.append("source data/cleaned differs from manifest snapshot (expected only if it was intentionally changed later)")
    checks["source_snapshot_matches_manifest"] = live_unchanged

    # 2) Staged text detects stale price/stock/mojibake.
    for path in sorted(staged_dir.glob("*.txt")):
        text = path.read_text(encoding="utf-8")
        if "\ufffd" in text:
            errors.append(f"{path.name}: replacement character present")
        for label, pattern in FORBIDDEN_STAGED_PATTERNS.items():
            if pattern.search(text):
                errors.append(f"{path.name}: forbidden {label} pattern present")
    checks["no_stale_price_stock_or_mojibake"] = not any(
        "forbidden" in e or "replacement character" in e for e in errors
    )

    # 3) Product schema + uniqueness + metadata consistency.
    products_file = staged_dir / "products.txt"
    product_entries = []
    if not products_file.exists():
        errors.append("products.txt missing from staging")
    else:
        product_entries = parse_product_entries(products_file.read_text(encoding="utf-8"))
        names = []
        for entry in product_entries:
            if not entry["name"] or not entry["category"]:
                errors.append(f"product entry missing PRODUCT/Category: {entry!r}")
            if not entry.get("description"):
                errors.append(f"product {entry['name']!r} has no Description")
            names.append(entry["name"].lower())
        if len(names) != len(set(names)):
            errors.append("duplicate product names in staged products.txt")
        checks["product_entries"] = len(product_entries)
        checks["product_names_unique"] = len(names) == len(set(names))

        # Metadata extraction must recover names/categories for each chunk.
        metadata_ok = True
        for entry in product_entries:
            chunks = chunk_product_entry(entry)
            if not chunks:
                metadata_ok = False
                errors.append(f"product {entry['name']!r} produced no chunks")
            for doc, meta in chunks:
                if meta.get("product_name") != entry["name"] or meta.get("category") != entry["category"]:
                    metadata_ok = False
                    errors.append(f"metadata mismatch for {entry['name']!r}")
                if meta.get("product_name") in (None, "", "Unknown"):
                    metadata_ok = False
                    errors.append(f"unknown product metadata for {entry['name']!r}")
        checks["chunk_metadata_valid"] = metadata_ok

    # 4) Live Mongo comparison (active catalogue snapshot recorded in manifest).
    live_names = {p["name"] for p in manifest.get("live_products", [])}
    staged_names = {e["name"] for e in product_entries}
    if live_names and staged_names != live_names:
        errors.append(
            f"staged products {sorted(staged_names)} differ from manifest live products {sorted(live_names)}"
        )
    checks["staged_products_match_live_snapshot"] = bool(live_names) and staged_names == live_names

    # 5) Duplicate content check (near-duplicate chunk tokens).
    duplicate_chunks = _find_duplicate_chunks(staged_dir)
    if duplicate_chunks:
        warnings.append(f"near-duplicate staged chunks: {duplicate_chunks[:5]}")
    checks["near_duplicate_chunks"] = duplicate_chunks
    if any(c["name"].startswith("product_") for c in duplicate_chunks):
        errors.append("staged product detail page duplicates are present")

    status = "PASS" if not errors else "FAIL"
    report = {
        "status": status,
        "run_id": manifest.get("run_id"),
        "staged_dir": str(staged_dir),
        "checks": checks,
        "errors": errors,
        "warnings": warnings,
        "live_kb_modified": False,
    }
    write_json(staged_dir / "validation.json", report)
    return report


def _find_duplicate_chunks(staged_dir: Path) -> List[dict]:
    texts: List[Tuple[str, str]] = []
    for path in sorted(staged_dir.glob("*.txt")):
        if path.stem == "products":
            for entry in parse_product_entries(path.read_text(encoding="utf-8")):
                texts.append((f"product:{entry['name']}", normalize_unicode(entry.get("description", ""))))
        else:
            texts.append((path.name, normalize_unicode(path.read_text(encoding="utf-8"))))
    seen = {}
    duplicates = []
    for name, text in texts:
        normalized = " ".join(re.findall(r"[a-z0-9]+", text.lower()))
        if not normalized:
            continue
        digest = sha256_bytes(normalized.encode())
        if digest in seen:
            duplicates.append({"name": name, "duplicate_of": seen[digest]})
        else:
            seen[digest] = name
    return duplicates


# --------------------------------------------------------------------------
# incremental change detection + sync
# --------------------------------------------------------------------------
def _assert_isolated_chroma(
    chroma_dir: Path, allow_live: bool = False, live_chroma_dir: Optional[Path] = None
) -> None:
    resolved = Path(chroma_dir).resolve()
    live = Path(live_chroma_dir or LIVE_CHROMA_DIR).resolve()
    if resolved == live and not allow_live:
        raise ValueError("Refusing to index the live chroma_db path without explicit approval --confirm-live.")


def _snapshot_collection(collection) -> Dict[str, dict]:
    data = collection.get(include=["documents", "metadatas", "embeddings"])
    ids = list(data.get("ids") or [])
    documents = list(data.get("documents") or [])
    metadatas = list(data.get("metadatas") or [])
    embeddings = data.get("embeddings")
    if embeddings is None:
        embeddings = [None] * len(ids)
    else:
        embeddings = list(embeddings)
    snapshot: Dict[str, dict] = {}
    for i, chunk_id in enumerate(ids):
        emb = embeddings[i] if i < len(embeddings) else None
        snapshot[str(chunk_id)] = {
            "document": documents[i] if i < len(documents) else "",
            "metadata": (metadatas[i] if i < len(metadatas) else {}) or {},
            "embedding": [float(x) for x in emb] if emb is not None else None,
        }
    return snapshot


def read_collection_snapshot(chroma_dir: Path, collection_name: str) -> Dict[str, dict]:
    """Read an existing collection without creating/modifying it when absent."""
    chroma_dir = Path(chroma_dir)
    if not chroma_dir.exists():
        return {}
    try:
        import chromadb

        client = chromadb.PersistentClient(path=str(chroma_dir))
        try:
            collection = client.get_collection(collection_name)
        except Exception:
            return {}
        return _snapshot_collection(collection)
    except Exception:
        return {}


def _source_key(meta: dict) -> str:
    meta = meta or {}
    if str(meta.get("source", "")).lower() == "product":
        return f"product:{meta.get('product_name', 'Unknown')}"
    return f"page:{meta.get('page', 'page')}"


def _plan_source_digests(plan: List[Tuple[str, dict, str]]) -> Dict[str, Dict[str, str]]:
    sources: Dict[str, Dict[str, str]] = {}
    for chunk_id, meta, doc in plan:
        sig = sha256_bytes(f"{chunk_id}|{doc}|{json.dumps(meta, sort_keys=True, ensure_ascii=False)}".encode("utf-8"))
        sources.setdefault(_source_key(meta), {})[chunk_id] = sig
    return sources


def _snapshot_source_digests(snapshot: Dict[str, dict]) -> Dict[str, Dict[str, str]]:
    sources: Dict[str, Dict[str, str]] = {}
    for chunk_id, entry in snapshot.items():
        meta = entry.get("metadata") or {}
        doc = entry.get("document") or ""
        sig = sha256_bytes(f"{chunk_id}|{doc}|{json.dumps(meta, sort_keys=True, ensure_ascii=False)}".encode("utf-8"))
        sources.setdefault(_source_key(meta), {})[chunk_id] = sig
    return sources


def diff_plan_against_snapshot(
    plan: List[Tuple[str, dict, str]], snapshot: Dict[str, dict]
) -> dict:
    new_ids = set()
    new_sources = _plan_source_digests(plan)
    added_chunks: List[str] = []
    modified_chunks: List[str] = []
    reembed_chunks: List[str] = []
    for chunk_id, meta, doc in plan:
        new_ids.add(chunk_id)
        old = snapshot.get(chunk_id)
        if old is None:
            added_chunks.append(chunk_id)
            reembed_chunks.append(chunk_id)
            continue
        if old.get("document") != doc or (old.get("metadata") or {}) != meta:
            modified_chunks.append(chunk_id)
            if old.get("document") != doc or old.get("embedding") is None:
                reembed_chunks.append(chunk_id)
    removed_chunks = sorted(chunk_id for chunk_id in snapshot if chunk_id not in new_ids)
    old_sources = _snapshot_source_digests(snapshot)
    new_source_keys = set(new_sources)
    old_source_keys = set(old_sources)
    added_sources = sorted(new_source_keys - old_source_keys)
    removed_sources = sorted(old_source_keys - new_source_keys)
    modified_sources = sorted(
        key
        for key in (new_source_keys & old_source_keys)
        if new_sources[key] != old_sources[key]
    )
    return {
        "has_changes": bool(
            added_chunks
            or modified_chunks
            or removed_chunks
            or added_sources
            or removed_sources
            or modified_sources
        ),
        "added_chunks": added_chunks,
        "modified_chunks": modified_chunks,
        "removed_chunks": removed_chunks,
        "reembed_chunks": reembed_chunks,
        "added_sources": added_sources,
        "modified_sources": modified_sources,
        "removed_sources": removed_sources,
        "unchanged_chunks": len(plan) - len(added_chunks) - len(modified_chunks),
    }


def detect_kb_changes(
    cleaned_dir: Path,
    chroma_dir: Path,
    collection_name: str = COLLECTION_NAME,
) -> dict:
    """Detect added/modified/removed sources/chunks without embedding."""
    plan = chunk_plan_from_dir(cleaned_dir)
    snapshot = read_collection_snapshot(chroma_dir, collection_name)
    diff = diff_plan_against_snapshot(plan, snapshot)
    diff["planned_chunks"] = len(plan)
    diff["existing_chunks"] = len(snapshot)
    return diff


def sync_collection(
    cleaned_dir: Path,
    chroma_dir: Path,
    collection_name: str = COLLECTION_NAME,
    allow_live: bool = False,
    embed_fn: Optional[Callable] = None,
    dry_run: bool = False,
    live_chroma_dir: Optional[Path] = None,
) -> dict:
    """Incrementally update a Chroma collection: only changed chunks are
    embedded/upserted, stale chunks are deleted by id and unchanged chunks are
    never re-embedded or duplicated."""
    cleaned_dir = Path(cleaned_dir)
    chroma_dir = Path(chroma_dir)
    _assert_isolated_chroma(chroma_dir, allow_live=allow_live, live_chroma_dir=live_chroma_dir)
    plan = chunk_plan_from_dir(cleaned_dir)
    if not plan:
        raise RuntimeError("No chunks generated from cleaned KB.")
    snapshot = read_collection_snapshot(chroma_dir, collection_name)
    diff = diff_plan_against_snapshot(plan, snapshot)
    base_report = {
        "collection": collection_name,
        "chroma_dir": str(chroma_dir),
        "chunk_count": len(plan),
        "existing_chunks": len(snapshot),
        "added_chunks": diff["added_chunks"],
        "modified_chunks": diff["modified_chunks"],
        "removed_chunks": diff["removed_chunks"],
        "added_sources": diff["added_sources"],
        "modified_sources": diff["modified_sources"],
        "removed_sources": diff["removed_sources"],
        "unchanged_chunks": diff["unchanged_chunks"],
        "reembed_chunks": diff["reembed_chunks"],
    }
    if not diff["has_changes"]:
        base_report.update(
            {
                "status": "UNCHANGED",
                "skipped": True,
                "embedded_chunks": 0,
                "reused_embeddings": 0,
                "live_kb_modified": False,
            }
        )
        return base_report
    if dry_run:
        base_report.update(
            {
                "status": "PLANNED",
                "skipped": True,
                "embedded_chunks": len(diff["reembed_chunks"]),
                "reused_embeddings": 0,
                "live_kb_modified": False,
            }
        )
        return base_report

    import chromadb

    chroma_dir.mkdir(parents=True, exist_ok=True)
    client = chromadb.PersistentClient(path=str(chroma_dir))
    collection = client.get_or_create_collection(
        name=collection_name, metadata={"hnsw:space": "cosine"}
    )

    plan_by_id = {chunk_id: (meta, doc) for chunk_id, meta, doc in plan}
    changed_ids = set(diff["added_chunks"]) | set(diff["modified_chunks"])
    need_embed: List[str] = []
    reused: Dict[str, List[float]] = {}
    for chunk_id in changed_ids:
        old = snapshot.get(chunk_id)
        _meta, doc = plan_by_id[chunk_id]
        if old is not None and old.get("document") == doc and old.get("embedding") is not None:
            reused[chunk_id] = old["embedding"]
        else:
            need_embed.append(chunk_id)

    ordered_changed = [chunk_id for chunk_id, _, _ in plan if chunk_id in changed_ids]
    ordered_need_embed = [chunk_id for chunk_id, _, _ in plan if chunk_id in set(need_embed)]
    embeddings = _embed_documents(
        [plan_by_id[chunk_id][1] for chunk_id in ordered_need_embed], embed_fn
    )
    embed_map: Dict[str, List[float]] = dict(reused)
    embed_map.update({chunk_id: emb for chunk_id, emb in zip(ordered_need_embed, embeddings)})

    if ordered_changed:
        collection.upsert(
            ids=ordered_changed,
            documents=[plan_by_id[cid][1] for cid in ordered_changed],
            embeddings=[embed_map[cid] for cid in ordered_changed],
            metadatas=[plan_by_id[cid][0] for cid in ordered_changed],
        )
    if diff["removed_chunks"]:
        collection.delete(ids=diff["removed_chunks"])

    final_count = collection.count()
    if final_count != len(plan):
        raise RuntimeError(
            f"Index integrity check failed after sync: expected {len(plan)} chunks, found {final_count}"
        )

    base_report.update(
        {
            "status": "UPDATED",
            "skipped": False,
            "embedded_chunks": len(ordered_need_embed),
            "reused_embeddings": len(reused),
            "final_chunk_count": final_count,
            "live_kb_modified": bool(
                allow_live
                and chroma_dir.resolve()
                == Path(live_chroma_dir or LIVE_CHROMA_DIR).resolve()
            ),
        }
    )
    return base_report


# --------------------------------------------------------------------------
# isolated index + verify
# --------------------------------------------------------------------------


def index_staged(
    staged_dir: Path,
    chroma_dir: Path,
    collection_name: str = STAGED_COLLECTION_NAME,
    embed_fn: Optional[Callable] = None,
) -> dict:
    """Build or incrementally update an isolated Chroma index from validated docs."""
    staged_dir = Path(staged_dir)
    chroma_dir = Path(chroma_dir)
    _assert_isolated_chroma(chroma_dir)
    validation = validate_staged(staged_dir)
    if validation["status"] != "PASS":
        raise RuntimeError(f"Staged KB failed validation: {validation['errors']}")

    manifest = json.loads((staged_dir / "manifest.json").read_text(encoding="utf-8"))
    plan = chunk_plan_from_dir(staged_dir)
    if not plan:
        raise RuntimeError("No chunks generated from staged KB.")
    sync_report = sync_collection(
        staged_dir,
        chroma_dir,
        collection_name=collection_name,
        allow_live=False,
        embed_fn=embed_fn,
    )
    report = {
        "status": "PASS",
        "run_id": manifest.get("run_id"),
        "collection": collection_name,
        "chroma_dir": str(chroma_dir),
        "isolated_from_live": chroma_dir.resolve() != LIVE_CHROMA_DIR.resolve(),
        "live_kb_modified": False,
        "sync_status": sync_report.get("status"),
        "skipped": bool(sync_report.get("skipped")),
        "embedded_chunks": sync_report.get("embedded_chunks", 0),
        "reused_embeddings": sync_report.get("reused_embeddings", 0),
        "added_chunks": len(sync_report.get("added_chunks") or []),
        "modified_chunks": len(sync_report.get("modified_chunks") or []),
        "removed_chunks": len(sync_report.get("removed_chunks") or []),
        "chunk_count": len(plan),
        "product_chunks": sum(1 for _, meta, _ in plan if meta.get("source") == "product"),
        "page_chunks": sum(1 for _, meta, _ in plan if meta.get("source") == "page"),
        "unknown_product_metadata": sum(
            1 for _, meta, _ in plan if meta.get("source") == "product" and meta.get("product_name") in (None, "", "Unknown")
        ),
        "chunks_by_source": _count_by_plan(plan),
    }
    write_json(staged_dir / "index_report.json", report)
    return report


def _count_by_plan(plan) -> dict:
    counts: Dict[str, int] = {}
    for _, meta, _ in plan:
        key = meta.get("product_name") if meta.get("source") == "product" else meta.get("page", "page")
        counts[str(key)] = counts.get(str(key), 0) + 1
    return counts


def _count_by(chunks) -> dict:
    counts: Dict[str, int] = {}
    for _, _, meta, _ in chunks:
        key = meta.get("product_name") if meta.get("source") == "product" else meta.get("page", "page")
        counts[str(key)] = counts.get(str(key), 0) + 1
    return counts


def _build_verification_queries(staged_dir: Path, collection) -> List[dict]:
    products_file = Path(staged_dir) / "products.txt"
    queries: List[dict] = []
    if products_file.exists():
        for entry in parse_product_entries(products_file.read_text(encoding="utf-8"))[:4]:
            queries.append(
                {
                    "question": f"Tell me about {entry['name']}",
                    "expect_contains": entry["name"],
                }
            )
    data = collection.get(include=["documents", "metadatas"])
    combined = " ".join(str(d or "") for d in (data.get("documents") or []))
    combined += " " + " ".join(str(m or {}) for m in (data.get("metadatas") or []))
    if re.search(r"privacy", combined, re.IGNORECASE):
        queries.append({"question": "What is your privacy policy?", "expect_contains": "privacy"})
    phone_match = re.search(r"0\d{3}-\d{7}", combined)
    if phone_match:
        queries.append(
            {
                "question": "How can I contact LumeLuxe?",
                "expect_contains": phone_match.group(0),
            }
        )
    return queries


def verify_staged_index(
    staged_dir: Path,
    chroma_dir: Path,
    collection_name: str = STAGED_COLLECTION_NAME,
    embed_fn: Optional[Callable] = None,
    allow_live: bool = False,
    live_chroma_dir: Optional[Path] = None,
    report_name: str = "retrieval_verification.json",
    queries: Optional[List[dict]] = None,
) -> dict:
    """Run deterministic retrieval checks against the staged/live index."""
    staged_dir = Path(staged_dir)
    chroma_dir = Path(chroma_dir)
    _assert_isolated_chroma(chroma_dir, allow_live=allow_live, live_chroma_dir=live_chroma_dir)
    import chromadb

    client = chromadb.PersistentClient(path=str(chroma_dir))
    collection = client.get_collection(collection_name)
    count = collection.count()
    if count == 0:
        report = {
            "status": "FAIL",
            "collection": collection_name,
            "chunk_count": 0,
            "isolated_from_live": chroma_dir.resolve() != LIVE_CHROMA_DIR.resolve(),
            "live_kb_modified": False,
            "queries": [],
            "errors": ["isolated collection is empty"],
        }
        write_json(staged_dir / report_name, report)
        return report

    if queries is None:
        queries = _build_verification_queries(staged_dir, collection)
    results = []
    all_pass = bool(queries)
    for q in queries:
        embedding = _embed_query(q["question"], embed_fn)
        res = collection.query(
            query_embeddings=embedding,
            n_results=min(5, count),
            include=["documents", "distances", "metadatas"],
        )
        docs = res.get("documents", [[]])[0] if res.get("documents") else []
        metas = res.get("metadatas", [[]])[0] if res.get("metadatas") else []
        combined_meta = " ".join(str(m) for m in metas).lower()
        combined_docs = " ".join(docs).lower()
        expected = q["expect_contains"].lower()
        ok = expected in combined_meta or expected in combined_docs
        if not ok:
            all_pass = False
        top_meta = metas[0] if metas else {}
        results.append(
            {
                "question": q["question"],
                "expected_contains": q["expect_contains"],
                "passed": ok,
                "top_metadata": top_meta,
                "top_distance": (res.get("distances") or [[None]])[0][0],
            }
        )
    report = {
        "status": "PASS" if all_pass and count > 0 else "FAIL",
        "collection": collection_name,
        "chroma_dir": str(chroma_dir),
        "chunk_count": count,
        "isolated_from_live": chroma_dir.resolve() != LIVE_CHROMA_DIR.resolve(),
        "live_kb_modified": False,
        "queries": results,
    }
    if not queries:
        report["errors"] = ["no verification queries could be derived"]
    write_json(staged_dir / report_name, report)
    return report


# --------------------------------------------------------------------------
# apply / rollback (approval-gated; never run without human approval)
# --------------------------------------------------------------------------
def _clear_chroma_clients() -> None:
    """Release cached Chroma clients so Windows file locks are dropped before
    copying/replacing index files and so reads see restored backups."""
    try:
        from chromadb.api.client import SharedSystemClient

        SharedSystemClient.clear_system_cache()
    except Exception:
        pass
    gc.collect()


def _backup_live(
    backup_dir: Path,
    cleaned_dir: Optional[Path] = None,
    chroma_dir: Optional[Path] = None,
) -> dict:
    backup_dir = Path(backup_dir)
    cleaned_dir = Path(cleaned_dir or LIVE_CLEANED_DIR)
    chroma_dir = Path(chroma_dir or LIVE_CHROMA_DIR)
    _clear_chroma_clients()
    backup_dir.mkdir(parents=True, exist_ok=True)
    files = {}
    existed = {}
    for label, src in (("cleaned", cleaned_dir), ("chroma_db", chroma_dir)):
        existed[label] = src.exists()
        if not src.exists():
            continue
        dest = backup_dir / label
        shutil.copytree(src, dest, dirs_exist_ok=True)
        files[label] = sha256_tree(src, exts=None)
    manifest = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "backup_dir": str(backup_dir),
        "cleaned_dir": str(cleaned_dir),
        "chroma_dir": str(chroma_dir),
        "existed": existed,
        "files": files,
    }
    write_json(backup_dir / "backup_manifest.json", manifest)
    return manifest


def _sync_cleaned_from_staged(staged_dir: Path, live_cleaned_dir: Path) -> dict:
    staged_dir = Path(staged_dir)
    live_cleaned_dir = Path(live_cleaned_dir)
    live_cleaned_dir.mkdir(parents=True, exist_ok=True)
    staged_hashes = sha256_tree(staged_dir)
    live_hashes = sha256_tree(live_cleaned_dir)
    added = sorted(set(staged_hashes) - set(live_hashes))
    modified = sorted(
        name for name in set(staged_hashes) & set(live_hashes)
        if staged_hashes[name] != live_hashes[name]
    )
    removed = sorted(set(live_hashes) - set(staged_hashes))
    for name in removed:
        try:
            (live_cleaned_dir / name).unlink()
        except FileNotFoundError:
            pass
    for name in added + modified:
        temp = live_cleaned_dir / f".{name}.tmp"
        shutil.copy2(staged_dir / name, temp)
        os.replace(temp, live_cleaned_dir / name)
    return {"added_files": added, "modified_files": modified, "removed_files": removed}


def _restore_live_dirs(
    backup_dir: Path, cleaned_dir: Optional[Path] = None, chroma_dir: Optional[Path] = None
) -> None:
    backup_dir = Path(backup_dir)
    cleaned_dir = Path(cleaned_dir or LIVE_CLEANED_DIR)
    chroma_dir = Path(chroma_dir or LIVE_CHROMA_DIR)
    cleaned_backup = backup_dir / "cleaned"
    chroma_backup = backup_dir / "chroma_db"
    manifest_path = backup_dir / "backup_manifest.json"
    existed = {}
    if manifest_path.exists():
        try:
            existed = json.loads(manifest_path.read_text(encoding="utf-8")).get("existed", {})
        except Exception:
            existed = {}
    if cleaned_backup.exists():
        cleaned_dir.mkdir(parents=True, exist_ok=True)
        backup_files = {p.name for p in cleaned_backup.glob("*.txt")}
        for old in list(cleaned_dir.glob("*.txt")):
            if old.name not in backup_files:
                old.unlink()
        for path in sorted(cleaned_backup.glob("*.txt")):
            shutil.copy2(path, cleaned_dir / path.name)
    elif existed.get("cleaned") is False:
        for old in list(cleaned_dir.glob("*.txt")):
            old.unlink()
    if chroma_backup.exists():
        last_error: Optional[Exception] = None
        for _attempt in range(5):
            try:
                _clear_chroma_clients()
                if chroma_dir.exists():
                    shutil.rmtree(chroma_dir)
                shutil.copytree(chroma_backup, chroma_dir)
                last_error = None
                break
            except (PermissionError, OSError) as exc:
                last_error = exc
                gc.collect()
                time.sleep(0.2)
        if last_error is not None:
            raise last_error
    elif existed.get("chroma_db") is False:
        if chroma_dir.exists():
            shutil.rmtree(chroma_dir, ignore_errors=True)


def apply_staged(
    staged_dir: Path,
    backup_dir: Path,
    approved_by: str,
    confirm_apply: bool,
    confirm_live: bool,
    live_cleaned_dir: Optional[Path] = None,
    live_chroma_dir: Optional[Path] = None,
    collection_name: str = COLLECTION_NAME,
    embed_fn: Optional[Callable] = None,
    verify_after: bool = True,
) -> dict:
    if not confirm_apply or not approved_by.strip():
        raise PermissionError(
            "Human approval required: pass --approved-by <name> and --confirm-apply. "
            "No live KB or Chroma file was changed."
        )
    if not confirm_live:
        raise PermissionError("Human approval required: pass --confirm-live to replace live KB/index.")
    staged_dir = Path(staged_dir)
    live_cleaned_dir = Path(live_cleaned_dir or LIVE_CLEANED_DIR)
    live_chroma_dir = Path(live_chroma_dir or LIVE_CHROMA_DIR)
    validation = validate_staged(staged_dir)
    if validation["status"] != "PASS":
        raise RuntimeError(f"Staged KB failed validation: {validation['errors']}")

    # Verified isolated index must exist and pass before promotion.
    verification_path = staged_dir / "retrieval_verification.json"
    if not verification_path.exists():
        raise RuntimeError("Run index-staged and verify-staged successfully before applying.")
    verification = json.loads(verification_path.read_text(encoding="utf-8"))
    if verification.get("status") != "PASS":
        raise RuntimeError("Isolated retrieval verification did not pass.")
    verified_chroma = Path(verification.get("chroma_dir") or (staged_dir / "chroma_isolated"))
    if not verified_chroma.exists():
        raise RuntimeError("Verified isolated index directory is missing; re-run index/verify.")

    backup_manifest = _backup_live(backup_dir, live_cleaned_dir, live_chroma_dir)
    try:
        file_sync = _sync_cleaned_from_staged(staged_dir, live_cleaned_dir)
        # Incremental live update: only changed chunks are embedded/upserted;
        # stale ids are deleted. The collection is never dropped/replaced.
        sync_report = sync_collection(
            staged_dir,
            live_chroma_dir,
            collection_name=collection_name,
            allow_live=True,
            embed_fn=embed_fn,
            live_chroma_dir=live_chroma_dir,
        )
        live_verification = None
        if verify_after:
            live_verification = verify_staged_index(
                staged_dir,
                live_chroma_dir,
                collection_name=collection_name,
                embed_fn=embed_fn,
                allow_live=True,
                live_chroma_dir=live_chroma_dir,
                report_name="live_retrieval_verification.json",
            )
            if live_verification.get("status") != "PASS":
                raise RuntimeError(
                    f"Live retrieval verification failed after update: {live_verification}"
                )
        report = {
            "status": "PASS",
            "applied_at": datetime.now(timezone.utc).isoformat(),
            "approved_by": approved_by,
            "staged_dir": str(staged_dir),
            "backup_dir": str(backup_dir),
            "backup_files": backup_manifest.get("files"),
            "chunk_count": len(chunk_plan_from_dir(staged_dir)),
            "sync_report": sync_report,
            "file_sync": file_sync,
            "live_verification": live_verification,
            "live_kb_modified": True,
        }
    except Exception as exc:
        # Recover automatically from any failed live-affecting operation.
        try:
            _restore_live_dirs(backup_dir, live_cleaned_dir, live_chroma_dir)
            rollback_error = None
        except Exception as restore_exc:  # pragma: no cover - defensive
            rollback_error = f"{type(restore_exc).__name__}: {restore_exc}"
        write_json(
            Path(backup_dir) / "auto_rollback_report.json",
            {
                "restored_at": datetime.now(timezone.utc).isoformat(),
                "failed_with": f"{type(exc).__name__}: {exc}",
                "restored": rollback_error is None,
                "rollback_error": rollback_error,
            },
        )
        raise RuntimeError(
            "KB update failed and live KB/index was restored from backup."
            if rollback_error is None
            else f"KB update failed and rollback also failed: {rollback_error}"
        ) from exc
    write_json(staged_dir / "apply_report.json", report)
    return report


def rollback_live(
    backup_dir: Path,
    confirm_rollback: bool,
    approved_by: str,
    live_cleaned_dir: Optional[Path] = None,
    live_chroma_dir: Optional[Path] = None,
) -> dict:
    if not confirm_rollback or not approved_by.strip():
        raise PermissionError(
            "Human approval required: pass --approved-by <name> and --confirm-rollback."
        )
    backup_dir = Path(backup_dir)
    live_cleaned_dir = Path(live_cleaned_dir or LIVE_CLEANED_DIR)
    live_chroma_dir = Path(live_chroma_dir or LIVE_CHROMA_DIR)
    manifest_path = backup_dir / "backup_manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"Backup manifest missing: {manifest_path}")
    _restore_live_dirs(backup_dir, live_cleaned_dir, live_chroma_dir)
    report = {
        "status": "PASS",
        "rolled_back_at": datetime.now(timezone.utc).isoformat(),
        "approved_by": approved_by,
        "backup_dir": str(backup_dir),
    }
    write_json(backup_dir / "rollback_report.json", report)
    return report


# --------------------------------------------------------------------------
# automatic approved KB synchronization
# --------------------------------------------------------------------------
def sync_kb(
    source_dir: Path,
    staged_dir: Path,
    isolated_chroma_dir: Path,
    *,
    backup_dir: Optional[Path] = None,
    approved_by: str = "",
    confirm_apply: bool = False,
    confirm_live: bool = False,
    products_snapshot: Optional[Tuple[List[dict], Dict[str, str]]] = None,
    products_provider: Optional[Callable[[], Tuple[List[dict], Dict[str, str]]]] = None,
    live_cleaned_dir: Optional[Path] = None,
    live_chroma_dir: Optional[Path] = None,
    collection_name: str = COLLECTION_NAME,
    staged_collection_name: str = STAGED_COLLECTION_NAME,
    embed_fn: Optional[Callable] = None,
) -> dict:
    """Detect approved KB changes, stage+validate+verify them, and (only with
    explicit human approval) promote them incrementally with backup/rollback.

    Without all three approval inputs this never touches the live KB/index.
    """
    source_dir = Path(source_dir)
    staged_dir = Path(staged_dir)
    isolated_chroma_dir = Path(isolated_chroma_dir)
    live_cleaned_dir = Path(live_cleaned_dir or LIVE_CLEANED_DIR)
    live_chroma_dir = Path(live_chroma_dir or LIVE_CHROMA_DIR)
    if staged_dir.resolve() == live_cleaned_dir.resolve():
        raise ValueError("Staging directory must not be the live cleaned directory.")
    if isolated_chroma_dir.resolve() == live_chroma_dir.resolve():
        raise ValueError("Isolated index path must not be the live chroma_db path.")

    manifest = stage_kb(
        source_dir,
        staged_dir,
        products_snapshot=products_snapshot,
        products_provider=products_provider,
    )
    staged_validation = validate_staged(staged_dir)
    if staged_validation["status"] != "PASS":
        report = {
            "status": "FAIL",
            "stage": "validation",
            "errors": staged_validation.get("errors", []),
            "live_kb_modified": False,
            "run_id": manifest.get("run_id"),
        }
        write_json(staged_dir / "sync_report.json", report)
        return report

    plan = chunk_plan_from_dir(staged_dir)
    staged_hashes = sha256_tree(staged_dir)
    live_hashes = sha256_tree(live_cleaned_dir)
    added_files = sorted(set(staged_hashes) - set(live_hashes))
    removed_files = sorted(set(live_hashes) - set(staged_hashes))
    modified_files = sorted(
        name
        for name in set(staged_hashes) & set(live_hashes)
        if staged_hashes[name] != live_hashes[name]
    )
    live_snapshot = read_collection_snapshot(live_chroma_dir, collection_name)
    index_diff = diff_plan_against_snapshot(plan, live_snapshot)
    source_changes = bool(added_files or removed_files or modified_files)
    has_changes = source_changes or index_diff["has_changes"]
    change_summary = {
        "has_changes": has_changes,
        "added_files": added_files,
        "modified_files": modified_files,
        "removed_files": removed_files,
        "added_sources": index_diff["added_sources"],
        "modified_sources": index_diff["modified_sources"],
        "removed_sources": index_diff["removed_sources"],
        "added_chunks": index_diff["added_chunks"],
        "modified_chunks": index_diff["modified_chunks"],
        "removed_chunks": index_diff["removed_chunks"],
        "unchanged_chunks": index_diff["unchanged_chunks"],
        "reembed_chunks": index_diff["reembed_chunks"],
    }

    base = {
        "run_id": manifest.get("run_id"),
        "staged_dir": str(staged_dir),
        "source_dir": str(source_dir),
        "isolated_chroma_dir": str(isolated_chroma_dir),
        "change_summary": change_summary,
        "validation": staged_validation,
        "live_kb_modified": False,
    }
    if not has_changes:
        report = {
            **base,
            "status": "UNCHANGED",
            "skipped": True,
            "stage": "unchanged",
            "message": "No approved KB changes detected; skipped embedding and index updates.",
        }
        write_json(staged_dir / "sync_report.json", report)
        return report

    try:
        isolated_index = index_staged(
            staged_dir,
            isolated_chroma_dir,
            collection_name=staged_collection_name,
            embed_fn=embed_fn,
        )
        isolated_verify = verify_staged_index(
            staged_dir,
            isolated_chroma_dir,
            collection_name=staged_collection_name,
            embed_fn=embed_fn,
        )
    except Exception as exc:
        report = {
            **base,
            "status": "FAIL",
            "stage": "isolated_index_or_verification",
            "error": f"{type(exc).__name__}: {exc}",
            "message": "Isolated staging index failed; live KB/index was not modified.",
        }
        write_json(staged_dir / "sync_report.json", report)
        return report

    if isolated_verify.get("status") != "PASS":
        report = {
            **base,
            "status": "FAIL",
            "stage": "isolated_verification",
            "isolated_index": isolated_index,
            "isolated_verification": isolated_verify,
            "message": "Isolated retrieval validation failed; live KB/index was not modified.",
        }
        write_json(staged_dir / "sync_report.json", report)
        return report

    if not (confirm_apply and confirm_live and approved_by.strip()):
        report = {
            **base,
            "status": "STAGED_PENDING_HUMAN_APPROVAL",
            "skipped": False,
            "stage": "pending_human_approval",
            "isolated_index": isolated_index,
            "isolated_verification": isolated_verify,
            "message": "Staged, validated and isolated-verified. Live promotion requires --approved-by, --confirm-apply and --confirm-live.",
        }
        write_json(staged_dir / "sync_report.json", report)
        return report

    if backup_dir is None:
        raise ValueError("backup_dir is required before any live-affecting KB update.")
    try:
        apply_report = apply_staged(
            staged_dir,
            Path(backup_dir),
            approved_by=approved_by,
            confirm_apply=True,
            confirm_live=True,
            live_cleaned_dir=live_cleaned_dir,
            live_chroma_dir=live_chroma_dir,
            collection_name=collection_name,
            embed_fn=embed_fn,
        )
    except PermissionError:
        raise
    except Exception as exc:
        rollback_info = {}
        rollback_report_path = Path(backup_dir) / "auto_rollback_report.json"
        if rollback_report_path.exists():
            try:
                rollback_info = json.loads(rollback_report_path.read_text(encoding="utf-8"))
            except Exception:
                rollback_info = {}
        rolled_back = bool(rollback_info.get("restored"))
        report = {
            **base,
            "status": "FAIL_ROLLED_BACK" if rolled_back else "FAIL_ROLLBACK_ERROR",
            "stage": "live_apply",
            "error": f"{type(exc).__name__}: {exc}",
            "rolled_back": rolled_back,
            "backup_dir": str(backup_dir),
            "isolated_index": isolated_index,
            "isolated_verification": isolated_verify,
            "message": (
                "Live update failed; automatic rollback restored the pre-update backup."
                if rolled_back
                else "Live update failed and automatic rollback could not be confirmed; inspect the backup and restore manually."
            ),
        }
        write_json(staged_dir / "sync_report.json", report)
        return report

    report = {
        **base,
        "status": "APPLIED",
        "skipped": False,
        "stage": "applied",
        "live_kb_modified": True,
        "isolated_index": isolated_index,
        "isolated_verification": isolated_verify,
        "apply_report": apply_report,
    }
    write_json(staged_dir / "sync_report.json", report)
    return report


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def _cmd_stage(args) -> int:
    staged_dir = Path(args.staged)
    manifest = stage_kb(Path(args.source), staged_dir)
    print(json.dumps(
        {
            "status": "STAGED_PENDING_HUMAN_APPROVAL",
            "staged_dir": str(staged_dir),
            "run_id": manifest["run_id"],
            "files": sorted(manifest["staged_sha256"]),
            "products": [p["name"] for p in manifest["live_products"]],
            "excluded_sources": manifest["excluded_sources"],
            "live_kb_modified": False,
        },
        indent=2,
    ))
    return 0


def _cmd_validate(args) -> int:
    report = validate_staged(Path(args.staged))
    print(json.dumps(report, indent=2))
    return 0 if report["status"] == "PASS" else 1


def _cmd_index(args) -> int:
    report = index_staged(
        Path(args.staged), Path(args.chroma), collection_name=args.collection
    )
    print(json.dumps(report, indent=2))
    return 0


def _cmd_verify(args) -> int:
    report = verify_staged_index(
        Path(args.staged), Path(args.chroma), collection_name=args.collection
    )
    print(json.dumps(report, indent=2))
    return 0 if report["status"] == "PASS" else 1


def _cmd_apply(args) -> int:
    report = apply_staged(
        Path(args.staged),
        Path(args.backup_dir),
        approved_by=args.approved_by or "",
        confirm_apply=bool(args.confirm_apply),
        confirm_live=bool(args.confirm_live),
    )
    print(json.dumps(report, indent=2))
    return 0


def _cmd_rollback(args) -> int:
    report = rollback_live(
        Path(args.backup_dir),
        confirm_rollback=bool(args.confirm_rollback),
        approved_by=args.approved_by or "",
    )
    print(json.dumps(report, indent=2))
    return 0


def _cmd_sync(args) -> int:
    staged_dir = Path(args.staged)
    isolated = Path(args.isolated_chroma) if args.isolated_chroma else staged_dir.parent / f"{staged_dir.name}_chroma"
    report = sync_kb(
        Path(args.source),
        staged_dir,
        isolated,
        backup_dir=Path(args.backup_dir) if args.backup_dir else None,
        approved_by=args.approved_by or "",
        confirm_apply=bool(args.confirm_apply),
        confirm_live=bool(args.confirm_live),
        collection_name=args.collection,
    )
    print(json.dumps(report, indent=2))
    return 0 if report.get("status") in ("APPLIED", "UNCHANGED", "STAGED_PENDING_HUMAN_APPROVAL") else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="LumeLuxe staged KB maintenance (B6/E1).")
    sub = parser.add_subparsers(dest="command", required=True)

    p_stage = sub.add_parser("stage", help="Create a proposed cleaned KB in a new staging directory.")
    p_stage.add_argument("--source", default=str(DEFAULT_SOURCE_DIR))
    p_stage.add_argument(
        "--staged",
        default=str(DEFAULT_STAGING_ROOT / datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%SZ")),
    )
    p_stage.set_defaults(func=_cmd_stage)

    p_val = sub.add_parser("validate", help="Validate staged KB files/manifest.")
    p_val.add_argument("--staged", required=True)
    p_val.set_defaults(func=_cmd_validate)

    p_index = sub.add_parser("index-staged", help="Build an isolated Chroma index from staged KB.")
    p_index.add_argument("--staged", required=True)
    p_index.add_argument("--chroma", required=True)
    p_index.add_argument("--collection", default=STAGED_COLLECTION_NAME)
    p_index.set_defaults(func=_cmd_index)

    p_verify = sub.add_parser("verify-staged", help="Run retrieval smoke checks on isolated index.")
    p_verify.add_argument("--staged", required=True)
    p_verify.add_argument("--chroma", required=True)
    p_verify.add_argument("--collection", default=STAGED_COLLECTION_NAME)
    p_verify.set_defaults(func=_cmd_verify)

    p_apply = sub.add_parser("apply", help="Promote staged KB after explicit human approval.")
    p_apply.add_argument("--staged", required=True)
    p_apply.add_argument("--backup-dir", required=True)
    p_apply.add_argument("--approved-by", required=True)
    p_apply.add_argument("--confirm-apply", action="store_true")
    p_apply.add_argument("--confirm-live", action="store_true")
    p_apply.set_defaults(func=_cmd_apply)

    p_rollback = sub.add_parser("rollback", help="Restore live KB from backup after approval.")
    p_rollback.add_argument("--backup-dir", required=True)
    p_rollback.add_argument("--approved-by", required=True)
    p_rollback.add_argument("--confirm-rollback", action="store_true")
    p_rollback.set_defaults(func=_cmd_rollback)

    p_sync = sub.add_parser(
        "sync",
        help="Detect approved KB changes, stage/validate/isolated-verify, and apply incrementally with approval.",
    )
    p_sync.add_argument("--source", default=str(DEFAULT_SOURCE_DIR))
    p_sync.add_argument(
        "--staged",
        default=str(DEFAULT_STAGING_ROOT / datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%SZ")),
    )
    p_sync.add_argument("--isolated-chroma", default=None)
    p_sync.add_argument("--backup-dir", default=None)
    p_sync.add_argument("--approved-by", default="")
    p_sync.add_argument("--confirm-apply", action="store_true")
    p_sync.add_argument("--confirm-live", action="store_true")
    p_sync.add_argument("--collection", default=COLLECTION_NAME)
    p_sync.set_defaults(func=_cmd_sync)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:
        print(json.dumps({"status": "FAIL", "error": f"{type(exc).__name__}: {exc}"}, indent=2))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())