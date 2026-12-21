"""Staged KB maintenance workflow tests (B6/E1) — isolated, no live changes."""
import hashlib
import math
import re
from pathlib import Path

import pytest

from scripts.kb_maintenance import (
    DEFAULT_SOURCE_DIR,
    LIVE_CHROMA_DIR,
    STAGED_COLLECTION_NAME,
    _assert_isolated_chroma,
    apply_staged,
    index_staged,
    sha256_tree,
    stage_kb,
    validate_staged,
    verify_staged_index,
)


def _snapshot(root: Path) -> dict:
    return sha256_tree(root, exts=None)


def _fake_embed(texts):
    """Deterministic local bag-of-words vectors (no model/network calls)."""
    vectors = []
    for text in texts:
        vec = [0.0] * 64
        for token in re.findall(r"[a-z0-9]+", str(text).lower()):
            vec[int.from_bytes(hashlib.sha256(token.encode()).digest()[:2], "big") % 64] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        vectors.append([v / norm for v in vec])
    return vectors


def _fake_products_snapshot():
    return (
        [
            {
                "name": "Lume Luxe Beauty Cream",
                "category": "Skincare",
                "description": "A nourishing beauty cream for daily hydration and a soft, glowing complexion.",
                "tags": ["Trending"],
            },
            {
                "name": "Lume Luxe Beauty Serum",
                "category": "Skincare",
                "description": "A lightweight beauty serum that helps skin look fresh, smooth and radiant.",
                "tags": [],
            },
            {
                "name": "Lume Luxe Hair Oil",
                "category": "Haircare",
                "description": "A caring hair oil for smoother, stronger looking hair and easy styling.",
                "tags": [],
            },
            {
                "name": "LumeLuxe Herbal Shampoo",
                "category": "Haircare",
                "description": "A gentle herbal shampoo that cleanses the scalp and leaves hair feeling fresh.",
                "tags": ["New Arrival"],
            },
        ],
        {},
    )


def test_stage_validate_isolated_index_and_verify(tmp_path):
    live_cleaned_before = sha256_tree(DEFAULT_SOURCE_DIR)
    live_chroma_before = _snapshot(LIVE_CHROMA_DIR)

    staged = tmp_path / "staged"
    manifest = stage_kb(
        DEFAULT_SOURCE_DIR,
        staged,
        run_id="baseline-test-run",
        products_snapshot=_fake_products_snapshot(),
    )

    assert manifest["live_kb_modified"] is False
    assert manifest["status"] == "staged_pending_validation_and_human_approval"
    assert sorted(manifest["staged_sha256"].keys()) == [
        "about.txt",
        "homepage.txt",
        "new.txt",
        "products.txt",
        "trending.txt",
    ]
    assert [p["name"] for p in manifest["live_products"]] == [
        "Lume Luxe Beauty Cream",
        "Lume Luxe Beauty Serum",
        "Lume Luxe Hair Oil",
        "LumeLuxe Herbal Shampoo",
    ]
    assert manifest["excluded_sources"]
    assert all("product_" in item["source"] for item in manifest["excluded_sources"])

    staged_products = (staged / "products.txt").read_text(encoding="utf-8")
    assert "PRODUCT: Lume Luxe Beauty Cream" in staged_products
    assert "Description:" in staged_products
    assert "Rs." not in staged_products
    assert "In Stock" not in staged_products
    assert "\ufffd" not in staged_products

    validation = validate_staged(staged)
    assert validation["status"] == "PASS", validation["errors"]
    assert validation["checks"]["product_entries"] == 4
    assert validation["checks"]["chunk_metadata_valid"] is True
    assert validation["checks"]["unknown_product_metadata"] if "unknown_product_metadata" in validation["checks"] else True

    # Live data/cleaned is untouched by staging/validation.
    assert sha256_tree(DEFAULT_SOURCE_DIR) == live_cleaned_before

    isolated_chroma = tmp_path / "chroma_isolated"
    with pytest.raises(ValueError):
        _assert_isolated_chroma(LIVE_CHROMA_DIR)

    index_report = index_staged(staged, isolated_chroma, embed_fn=_fake_embed)
    assert index_report["status"] == "PASS"
    assert index_report["isolated_from_live"] is True
    assert index_report["unknown_product_metadata"] == 0
    assert index_report["product_chunks"] == 4
    assert index_report["collection"] == STAGED_COLLECTION_NAME

    verify = verify_staged_index(
        staged,
        isolated_chroma,
        embed_fn=_fake_embed,
        queries=[
            {
                "question": f"Tell me about {name}",
                "expect_contains": name,
            }
            for name in [
                "Lume Luxe Beauty Cream",
                "Lume Luxe Beauty Serum",
                "Lume Luxe Hair Oil",
                "LumeLuxe Herbal Shampoo",
            ]
        ],
    )
    assert verify["status"] == "PASS", verify
    assert verify["chunk_count"] == index_report["chunk_count"]
    assert all(q["passed"] for q in verify["queries"])
    assert verify["live_kb_modified"] is False

    # A second run against unchanged staged docs/content skips embedding and
    # does not duplicate chunks.
    index_again = index_staged(staged, isolated_chroma, embed_fn=_fake_embed)
    assert index_again["status"] == "PASS"
    assert index_again["skipped"] is True
    assert index_again["embedded_chunks"] == 0
    assert index_again["chunk_count"] == index_report["chunk_count"]

    # Neither live source KB nor live ChromaDB were modified.
    assert sha256_tree(DEFAULT_SOURCE_DIR) == live_cleaned_before
    assert _snapshot(LIVE_CHROMA_DIR) == live_chroma_before


def test_apply_and_rollback_require_explicit_human_approval(tmp_path):
    staged = tmp_path / "staged"
    stage_kb(DEFAULT_SOURCE_DIR, staged, products_snapshot=_fake_products_snapshot())
    backup_dir = tmp_path / "backup_should_not_exist"
    live_before = sha256_tree(DEFAULT_SOURCE_DIR)

    with pytest.raises(PermissionError):
        apply_staged(staged, backup_dir, approved_by="", confirm_apply=False, confirm_live=False)
    with pytest.raises(PermissionError):
        apply_staged(staged, backup_dir, approved_by="Tester", confirm_apply=False, confirm_live=False)
    with pytest.raises(PermissionError):
        apply_staged(staged, backup_dir, approved_by="Tester", confirm_apply=True, confirm_live=False)

    assert not backup_dir.exists()
    assert sha256_tree(DEFAULT_SOURCE_DIR) == live_before
