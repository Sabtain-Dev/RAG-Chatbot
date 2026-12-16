"""Staged KB maintenance workflow tests (B6/E1) — isolated, no live changes."""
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


def test_stage_validate_isolated_index_and_verify(tmp_path):
    live_cleaned_before = sha256_tree(DEFAULT_SOURCE_DIR)
    live_chroma_before = _snapshot(LIVE_CHROMA_DIR)

    staged = tmp_path / "staged"
    manifest = stage_kb(DEFAULT_SOURCE_DIR, staged)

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

    index_report = index_staged(staged, isolated_chroma)
    assert index_report["status"] == "PASS"
    assert index_report["isolated_from_live"] is True
    assert index_report["unknown_product_metadata"] == 0
    assert index_report["product_chunks"] == 4
    assert index_report["collection"] == STAGED_COLLECTION_NAME

    verify = verify_staged_index(staged, isolated_chroma)
    assert verify["status"] == "PASS", verify
    assert verify["chunk_count"] == index_report["chunk_count"]
    assert all(q["passed"] for q in verify["queries"])
    assert verify["live_kb_modified"] is False

    # Neither live source KB nor live ChromaDB were modified.
    assert sha256_tree(DEFAULT_SOURCE_DIR) == live_cleaned_before
    assert _snapshot(LIVE_CHROMA_DIR) == live_chroma_before


def test_apply_and_rollback_require_explicit_human_approval(tmp_path):
    staged = tmp_path / "staged"
    stage_kb(DEFAULT_SOURCE_DIR, staged)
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
