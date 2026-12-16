import re
import unicodedata

from app.rag.embeddings import create_embeddings
from app.rag.vectordb import collection

MAX_DISTANCE_THRESHOLD = 0.65
BROADER_DISTANCE_THRESHOLD = 0.88
DEFAULT_CANDIDATE_POOL = 20
NEAR_DUPLICATE_JACCARD = 0.80

STOPWORDS = {
    "a", "an", "the", "is", "are", "was", "were", "be", "been", "being",
    "do", "does", "did", "of", "to", "in", "on", "for", "with", "and", "or",
    "what", "which", "who", "how", "much", "many", "can", "could", "would",
    "should", "you", "your", "i", "me", "my", "we", "our", "it", "its",
    "this", "that", "these", "those", "about", "tell", "please", "have",
    "has", "there", "from", "at", "by", "as", "if", "any", "all",
}


def _tokens(text: str) -> set:
    normalized = unicodedata.normalize("NFKC", str(text or "")).lower()
    return {
        _singular(tok)
        for tok in re.findall(r"[a-z0-9]+", normalized)
        if tok not in STOPWORDS and len(tok) > 1
    }


def _singular(token: str) -> str:
    if len(token) > 3 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 3 and token.endswith(("ses", "xes", "zes", "ches", "shes")):
        return token[:-2]
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def _lexical_overlap(query_tokens: set, doc_tokens: set) -> float:
    if not query_tokens:
        return 0.0
    return len(query_tokens & doc_tokens) / len(query_tokens)


def _jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _distance_threshold(broader: bool, explicit: float | None) -> float:
    if explicit is not None:
        return explicit
    return BROADER_DISTANCE_THRESHOLD if broader else MAX_DISTANCE_THRESHOLD


def retrieve(
    question: str,
    top_k: int = 5,
    distance_threshold: float | None = None,
    broader: bool = False,
) -> list[dict]:
    """
    Broad vector retrieval + deterministic filtering/reranking/deduplication.

    Returns entries shaped {"document": str, "distance": float, "metadata": dict}
    (plus an internal "score" for ordering). It never mutates the vector store.
    """
    query = str(question or "").strip()
    if not query:
        return []

    try:
        total = collection.count()
    except Exception:
        total = 0
    if total <= 0:
        return []

    pool = max(int(top_k) * 4, DEFAULT_CANDIDATE_POOL)
    if broader:
        pool = max(int(top_k) * 5, DEFAULT_CANDIDATE_POOL + 10)
    n_results = min(total, pool)

    embeddings = create_embeddings([query], is_query=True)
    results = collection.query(
        query_embeddings=embeddings,
        n_results=n_results,
        include=["documents", "distances", "metadatas"],
    )

    docs = results["documents"][0] if results.get("documents") else []
    distances = results["distances"][0] if results.get("distances") else []
    raw_metadatas = results.get("metadatas")
    metadatas = raw_metadatas[0] if raw_metadatas and raw_metadatas[0] is not None else [{}] * len(docs)

    if not docs:
        return []

    threshold = _distance_threshold(broader, distance_threshold)
    query_tokens = _tokens(query)

    scored = []
    for doc, dist, meta in zip(docs, distances, metadatas):
        meta = meta or {}
        if dist is None or float(dist) > threshold:
            continue
        doc_tokens = _tokens(doc)
        lexical = _lexical_overlap(query_tokens, doc_tokens)
        metadata_tokens = _tokens(
            " ".join(
                str(meta.get(k, ""))
                for k in ("product_name", "category", "page")
                if meta.get(k)
            )
        )
        metadata_overlap = _lexical_overlap(query_tokens, metadata_tokens) if metadata_tokens else 0.0
        score = (1.0 - float(dist)) + (0.30 * lexical) + (0.15 * metadata_overlap)
        scored.append(
            {
                "document": doc,
                "distance": float(dist),
                "metadata": meta,
                "score": round(score, 6),
                "_tokens": doc_tokens,
            }
        )

    # Higher score first; closer distance as deterministic tiebreaker.
    scored.sort(key=lambda item: (-item["score"], item["distance"]))

    filtered = []
    kept_tokens = []
    for item in scored:
        doc_tokens = item.pop("_tokens", set())
        if any(_jaccard(doc_tokens, kept) >= NEAR_DUPLICATE_JACCARD for kept in kept_tokens):
            continue
        filtered.append(item)
        kept_tokens.append(doc_tokens)
        if len(filtered) >= int(top_k):
            break

    return filtered
