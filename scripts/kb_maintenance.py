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
import hashlib
import json
import os
import re
import shutil
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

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


def build_chunks_from_dir(cleaned_dir: Path) -> List[Tuple[str, List[float], dict, str]]:
    """Return (id, embedding, metadata, document) tuples for a cleaned dir."""
    from app.rag.embeddings import create_embeddings

    staged_items: List[Tuple[str, str, dict]] = []
    for path in sorted(cleaned_dir.glob("*.txt")):
        source_name = path.stem
        text = clean_source_text(path.read_text(encoding="utf-8"))
        if source_name == "products":
            entries = parse_product_entries(text)
            for entry in entries:
                for i, (doc, meta) in enumerate(chunk_product_entry(entry, source_name)):
                    chunk_id = f"products_{_slug(entry['name'])}_chunk_{i}"
                    staged_items.append((chunk_id, doc, meta))
            continue
        if len(text) < MIN_DOC_CHARS:
            continue
        for i, (doc, meta) in enumerate(chunk_page_document(source_name, text)):
            staged_items.append((f"{source_name}_chunk_{i}", doc, meta))

    documents = [item[1] for item in staged_items]
    if not documents:
        return []
    embeddings = create_embeddings(documents)
    return [
        (chunk_id, embedding, meta, doc)
        for (chunk_id, doc, meta), embedding in zip(staged_items, embeddings)
    ]


def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", normalize_unicode(value).lower()).strip("_") or "item"


def write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


# --------------------------------------------------------------------------
# stage
# --------------------------------------------------------------------------
def stage_kb(source_dir: Path, staged_dir: Path, run_id: Optional[str] = None) -> dict:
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

    live_products, category_names = _mongo_snapshot()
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
# isolated index + verify
# --------------------------------------------------------------------------
def _assert_isolated_chroma(chroma_dir: Path, allow_live: bool = False) -> None:
    resolved = Path(chroma_dir).resolve()
    if resolved == LIVE_CHROMA_DIR.resolve() and not allow_live:
        raise ValueError("Refusing to index the live chroma_db path without explicit approval --confirm-live.")


def index_staged(staged_dir: Path, chroma_dir: Path, collection_name: str = STAGED_COLLECTION_NAME) -> dict:
    """Build an isolated Chroma index from validated staged docs."""
    staged_dir = Path(staged_dir)
    chroma_dir = Path(chroma_dir)
    _assert_isolated_chroma(chroma_dir)
    validation = validate_staged(staged_dir)
    if validation["status"] != "PASS":
        raise RuntimeError(f"Staged KB failed validation: {validation['errors']}")

    import chromadb

    manifest = json.loads((staged_dir / "manifest.json").read_text(encoding="utf-8"))
    chunks = build_chunks_from_dir(staged_dir)
    if not chunks:
        raise RuntimeError("No chunks generated from staged KB.")

    chroma_dir.mkdir(parents=True, exist_ok=True)
    client = chromadb.PersistentClient(path=str(chroma_dir))
    try:
        client.delete_collection(collection_name)
    except Exception:
        pass
    collection = client.get_or_create_collection(
        name=collection_name, metadata={"hnsw:space": "cosine"}
    )
    collection.upsert(
        ids=[c[0] for c in chunks],
        documents=[c[3] for c in chunks],
        embeddings=[c[1] for c in chunks],
        metadatas=[c[2] for c in chunks],
    )
    report = {
        "status": "PASS",
        "run_id": manifest.get("run_id"),
        "collection": collection_name,
        "chroma_dir": str(chroma_dir),
        "isolated_from_live": chroma_dir.resolve() != LIVE_CHROMA_DIR.resolve(),
        "live_kb_modified": False,
        "chunk_count": len(chunks),
        "product_chunks": sum(1 for c in chunks if c[2].get("source") == "product"),
        "page_chunks": sum(1 for c in chunks if c[2].get("source") == "page"),
        "unknown_product_metadata": sum(
            1 for c in chunks if c[2].get("source") == "product" and c[2].get("product_name") in (None, "", "Unknown")
        ),
        "chunks_by_source": _count_by(chunks),
    }
    write_json(staged_dir / "index_report.json", report)
    return report


def _count_by(chunks) -> dict:
    counts: Dict[str, int] = {}
    for _, _, meta, _ in chunks:
        key = meta.get("product_name") if meta.get("source") == "product" else meta.get("page", "page")
        counts[str(key)] = counts.get(str(key), 0) + 1
    return counts


def verify_staged_index(
    staged_dir: Path, chroma_dir: Path, collection_name: str = STAGED_COLLECTION_NAME
) -> dict:
    """Run deterministic retrieval checks against the isolated staged index."""
    from app.rag.embeddings import create_embeddings

    staged_dir = Path(staged_dir)
    chroma_dir = Path(chroma_dir)
    _assert_isolated_chroma(chroma_dir)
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
        write_json(staged_dir / "retrieval_verification.json", report)
        return report

    queries = [
        {"question": "What are the benefits of the whitening beauty cream?", "expect_contains": "Lume Luxe Beauty Cream"},
        {"question": "Tell me about the herbal hair oil", "expect_contains": "Lume Luxe Hair Oil"},
        {"question": "What does the herbal shampoo do?", "expect_contains": "LumeLuxe Herbal Shampoo"},
        {"question": "Tell me about the beauty serum", "expect_contains": "Lume Luxe Beauty Serum"},
        {"question": "What is your privacy policy?", "expect_contains": "privacy"},
        {"question": "How can I contact LumeLuxe?", "expect_contains": "0331-6640555"},
    ]
    results = []
    all_pass = True
    for q in queries:
        embedding = create_embeddings([q["question"]], is_query=True)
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
    write_json(staged_dir / "retrieval_verification.json", report)
    return report


# --------------------------------------------------------------------------
# apply / rollback (approval-gated; never run without human approval)
# --------------------------------------------------------------------------
def _backup_live(backup_dir: Path) -> dict:
    backup_dir = Path(backup_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    files = {}
    for label, src in (("cleaned", LIVE_CLEANED_DIR), ("chroma_db", LIVE_CHROMA_DIR)):
        if not src.exists():
            continue
        dest = backup_dir / label
        shutil.copytree(src, dest, dirs_exist_ok=True)
        files[label] = sha256_tree(src, exts=None)
    manifest = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "backup_dir": str(backup_dir),
        "files": files,
    }
    write_json(backup_dir / "backup_manifest.json", manifest)
    return manifest


def apply_staged(
    staged_dir: Path,
    backup_dir: Path,
    approved_by: str,
    confirm_apply: bool,
    confirm_live: bool,
) -> dict:
    if not confirm_apply or not approved_by.strip():
        raise PermissionError(
            "Human approval required: pass --approved-by <name> and --confirm-apply. "
            "No live KB or Chroma file was changed."
        )
    if not confirm_live:
        raise PermissionError("Human approval required: pass --confirm-live to replace live KB/index.")
    staged_dir = Path(staged_dir)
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

    backup_manifest = _backup_live(Path(backup_dir))
    # Promote staged text docs only (never manifest/report JSON).
    for old in LIVE_CLEANED_DIR.glob("*.txt"):
        old.unlink()
    for path in sorted(staged_dir.glob("*.txt")):
        shutil.copy2(path, LIVE_CLEANED_DIR / path.name)

    # Rebuild live Chroma from promoted docs.
    import chromadb

    chunks = build_chunks_from_dir(LIVE_CLEANED_DIR)
    client = chromadb.PersistentClient(path=str(LIVE_CHROMA_DIR))
    try:
        client.delete_collection(COLLECTION_NAME)
    except Exception:
        pass
    collection = client.get_or_create_collection(
        name=COLLECTION_NAME, metadata={"hnsw:space": "cosine"}
    )
    collection.upsert(
        ids=[c[0] for c in chunks],
        documents=[c[3] for c in chunks],
        embeddings=[c[1] for c in chunks],
        metadatas=[c[2] for c in chunks],
    )
    report = {
        "status": "PASS",
        "applied_at": datetime.now(timezone.utc).isoformat(),
        "approved_by": approved_by,
        "staged_dir": str(staged_dir),
        "backup_dir": str(backup_dir),
        "backup_files": backup_manifest.get("files"),
        "chunk_count": len(chunks),
        "live_kb_modified": True,
    }
    write_json(staged_dir / "apply_report.json", report)
    return report


def rollback_live(backup_dir: Path, confirm_rollback: bool, approved_by: str) -> dict:
    if not confirm_rollback or not approved_by.strip():
        raise PermissionError(
            "Human approval required: pass --approved-by <name> and --confirm-rollback."
        )
    backup_dir = Path(backup_dir)
    manifest_path = backup_dir / "backup_manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"Backup manifest missing: {manifest_path}")
    cleaned_backup = backup_dir / "cleaned"
    chroma_backup = backup_dir / "chroma_db"
    if cleaned_backup.exists():
        for old in LIVE_CLEANED_DIR.glob("*.txt"):
            old.unlink()
        for path in sorted(cleaned_backup.glob("*.txt")):
            shutil.copy2(path, LIVE_CLEANED_DIR / path.name)
    if chroma_backup.exists():
        if LIVE_CHROMA_DIR.exists():
            shutil.rmtree(LIVE_CHROMA_DIR)
        shutil.copytree(chroma_backup, LIVE_CHROMA_DIR)
    report = {
        "status": "PASS",
        "rolled_back_at": datetime.now(timezone.utc).isoformat(),
        "approved_by": approved_by,
        "backup_dir": str(backup_dir),
    }
    write_json(backup_dir / "rollback_report.json", report)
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