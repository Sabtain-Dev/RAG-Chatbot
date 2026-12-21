"""Isolated end-to-end tests for incremental approved KB synchronization.

Every test uses temporary source/cleaned/Chroma directories and an injected
product snapshot plus deterministic local embeddings. Live MongoDB, live
`data/cleaned` and live `chroma_db` are never opened or modified.
"""
import hashlib
import json
import math
import re
from pathlib import Path

import pytest

from scripts import kb_maintenance as kb


def _fake_embed(texts):
    vectors = []
    for text in texts:
        vec = [0.0] * 64
        for token in re.findall(r"[a-z0-9]+", str(text).lower()):
            idx = int.from_bytes(hashlib.sha256(token.encode()).digest()[:2], "big") % 64
            vec[idx] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        vectors.append([v / norm for v in vec])
    return vectors


class TrackingEmbed:
    def __init__(self):
        self.calls = []
        self.fail = False

    def __call__(self, texts):
        texts = list(texts)
        self.calls.append(texts)
        if self.fail:
            raise RuntimeError("simulated embedding failure")
        return _fake_embed(texts)

    @property
    def embedded_count(self):
        return sum(len(call) for call in self.calls)


def _products(include_delta=False, beta_suffix="", gamma_suffix="", delta_suffix=""):
    products = [
        {
            "name": "Alpha Herbal Soap",
            "category": "Herbal Soap",
            "description": "A gentle herbal cleansing soap with natural botanicals for daily skin care.",
            "tags": ["Trending"],
        },
        {
            "name": "Beta Beauty Serum",
            "category": "Skincare",
            "description": "A lightweight facial serum that helps skin feel smooth, hydrated and refreshed."
            + beta_suffix,
            "tags": [],
        },
        {
            "name": "Gamma Hair Oil",
            "category": "Haircare",
            "description": "A nourishing hair oil formulated to soften dry hair and support a healthy shine."
            + gamma_suffix,
            "tags": [],
        },
    ]
    if include_delta:
        products.append(
            {
                "name": "Delta Night Cream",
                "category": "Skincare",
                "description": "A rich overnight cream that supports softer, smoother looking skin by morning."
                + delta_suffix,
                "tags": ["New Arrival"],
            }
        )
    return products, {}


def _make_source(root: Path) -> Path:
    source = root / "source"
    source.mkdir(parents=True, exist_ok=True)
    pages = {
        "about.txt": (
            "Source URL: internal://test/about\n"
            + "=" * 50
            + "\n\nLumeLuxe creates gentle skincare and haircare products for everyday routines. "
            "Our privacy policy explains how information shared through this website is handled. "
            "We focus on clear ingredient lists, thoughtful formulas and helpful customer guidance."
        ),
        "homepage.txt": (
            "Source URL: internal://test/home\n"
            + "=" * 50
            + "\n\nWelcome to LumeLuxe. Explore our range of herbal soaps, facial serums, "
            "beauty creams and hair care essentials designed for simple daily self care routines."
        ),
        "new.txt": (
            "Source URL: internal://test/new\n"
            + "=" * 50
            + "\n\nOur newest arrivals bring fresh formulas and carefully selected ingredients. "
            "Customers can discover seasonal favourites and updated product collections here."
        ),
        "trending.txt": (
            "Source URL: internal://test/trending\n"
            + "=" * 50
            + "\n\nTrending products are the items customers reach for most often. "
            "This collection highlights popular choices across skincare and haircare."
        ),
        "products.txt": (
            "Source URL: internal://legacy\n"
            + "=" * 50
            + "\n\nPRODUCT: Old Stale Product\nCategory: General\nPrice: Rs.999.00\n"
            "Description: An old catalogue entry that must be replaced during staging."
        ),
        "product_aaaaaaaaaaaaaaaaaaaaaaaa.txt": (
            "Source URL: https://example.invalid/product/aaaaaaaaaaaaaaaaaaaaaaaa\n"
            "==================================================\n\nDuplicate product detail page."
        ),
    }
    for name, text in pages.items():
        (source / name).write_text(text, encoding="utf-8")
    return source


def _logical(snapshot):
    return {
        chunk_id: {
            "document": entry.get("document"),
            "metadata": entry.get("metadata") or {},
        }
        for chunk_id, entry in snapshot.items()
    }


def _state(root: Path):
    return {"cleaned": kb.sha256_tree(root / "live_cleaned"), "chroma": _logical(kb.read_collection_snapshot(root / "live_chroma", kb.COLLECTION_NAME))}


def _run_sync(root, source, snapshot, embed, *, run_name, approved=False, backup_name=None):
    staged = root / f"staged_{run_name}"
    isolated = root / "isolated_chroma"
    backup = root / backup_name if backup_name else None
    report = kb.sync_kb(
        source,
        staged,
        isolated,
        backup_dir=backup,
        approved_by="Test Owner" if approved else "",
        confirm_apply=approved,
        confirm_live=approved,
        products_snapshot=snapshot,
        live_cleaned_dir=root / "live_cleaned",
        live_chroma_dir=root / "live_chroma",
        collection_name=kb.COLLECTION_NAME,
        staged_collection_name=kb.STAGED_COLLECTION_NAME,
        embed_fn=embed,
    )
    return report, staged


def _live_ids(root):
    snapshot = kb.read_collection_snapshot(root / "live_chroma", kb.COLLECTION_NAME)
    ids = list(snapshot)
    assert len(ids) == len(set(ids))
    return set(ids)


def test_incremental_sync_lifecycle_isolated(tmp_path, monkeypatch):
    source = _make_source(tmp_path)
    embed = TrackingEmbed()

    # ---- 1) Initial ingest + isolated verification + approved live apply ----
    report, staged_initial = _run_sync(
        tmp_path,
        source,
        _products(),
        embed,
        run_name="initial",
        approved=True,
        backup_name="backup_initial",
    )
    assert report["status"] == "APPLIED", report
    assert report["live_kb_modified"] is True
    assert report["isolated_verification"]["status"] == "PASS"
    assert report["apply_report"]["live_kb_modified"] is True
    assert report["change_summary"]["has_changes"] is True
    assert report["change_summary"]["added_chunks"]
    assert (tmp_path / "backup_initial" / "backup_manifest.json").exists()
    assert report["apply_report"]["backup_files"] is not None
    # Live cleaned KB has canonical staged files only (legacy product detail
    # duplicates are excluded, stale legacy catalogue was replaced).
    live_cleaned = tmp_path / "live_cleaned"
    assert sorted(p.name for p in live_cleaned.glob("*.txt")) == [
        "about.txt",
        "homepage.txt",
        "new.txt",
        "products.txt",
        "trending.txt",
    ]
    staged_products = (live_cleaned / "products.txt").read_text(encoding="utf-8")
    assert "PRODUCT: Alpha Herbal Soap" in staged_products
    assert "Old Stale Product" not in staged_products
    assert "Rs." not in staged_products
    initial_ids = _live_ids(tmp_path)
    initial_snapshot = kb.read_collection_snapshot(
        tmp_path / "live_chroma", kb.COLLECTION_NAME
    )
    assert "products_alpha_herbal_soap_chunk_0" in initial_ids
    assert "products_beta_beauty_serum_chunk_0" in initial_ids
    assert "about_chunk_0" in initial_ids
    assert staged_initial.exists()

    # ---- 2) Unchanged sync is skipped with no embedding calls -------------
    before_unchanged = _state(tmp_path)
    calls_before = embed.embedded_count
    unchanged_report, _ = _run_sync(
        tmp_path, source, _products(), embed, run_name="unchanged"
    )
    assert unchanged_report["status"] == "UNCHANGED", unchanged_report
    assert unchanged_report["skipped"] is True
    assert unchanged_report["live_kb_modified"] is False
    assert embed.embedded_count == calls_before
    assert _state(tmp_path) == before_unchanged
    assert not (tmp_path / "staged_unchanged" / "retrieval_verification.json").exists()

    # ---- 3) Modify one product: pending approval leaves live untouched, then
    #         approved apply embeds/upserts only the changed chunk -----------
    modified_snapshot = _products(beta_suffix=" Now with added niacinamide.")
    before_modify = _state(tmp_path)
    calls_before = embed.embedded_count
    pending, staged_modify = _run_sync(
        tmp_path, source, modified_snapshot, embed, run_name="modify_pending"
    )
    assert pending["status"] == "STAGED_PENDING_HUMAN_APPROVAL", pending
    assert pending["live_kb_modified"] is False
    assert _state(tmp_path) == before_modify
    assert pending["isolated_index"]["embedded_chunks"] == 1
    assert pending["isolated_index"]["modified_chunks"] == 1
    assert pending["isolated_index"]["added_chunks"] == 0
    assert pending["isolated_index"]["removed_chunks"] == 0
    assert pending["isolated_verification"]["status"] == "PASS"
    # Isolated verification queries also use the injected local embedding fn.
    assert embed.embedded_count > calls_before

    calls_before_apply = len(embed.calls)
    apply_modify = kb.apply_staged(
        staged_modify,
        tmp_path / "backup_modify",
        approved_by="Test Owner",
        confirm_apply=True,
        confirm_live=True,
        live_cleaned_dir=tmp_path / "live_cleaned",
        live_chroma_dir=tmp_path / "live_chroma",
        collection_name=kb.COLLECTION_NAME,
        embed_fn=embed,
    )
    assert apply_modify["status"] == "PASS"
    assert apply_modify["sync_report"]["embedded_chunks"] == 1
    assert apply_modify["sync_report"]["modified_chunks"] == ["products_beta_beauty_serum_chunk_0"]
    assert apply_modify["sync_report"]["removed_chunks"] == []
    assert apply_modify["sync_report"]["live_kb_modified"] is True
    # Only the single changed chunk was sent to the embedding function during
    # the live sync (followed by verification query embeddings).
    assert embed.calls[calls_before_apply][:1] == [
        "Page: Products\nPRODUCT: Beta Beauty Serum\nCategory: Skincare\n"
        "A lightweight facial serum that helps skin feel smooth, hydrated and refreshed. "
        "Now with added niacinamide."
    ]
    assert len(embed.calls[calls_before_apply]) == 1
    assert _live_ids(tmp_path) == initial_ids
    after_modify = kb.read_collection_snapshot(
        tmp_path / "live_chroma", kb.COLLECTION_NAME
    )
    assert "added niacinamide" in after_modify["products_beta_beauty_serum_chunk_0"]["document"]
    backup_manifest = json.loads(
        (tmp_path / "backup_modify" / "backup_manifest.json").read_text(encoding="utf-8")
    )
    assert backup_manifest["files"]["cleaned"] == before_modify["cleaned"]
    assert "added niacinamide" not in (
        tmp_path / "backup_modify" / "cleaned" / "products.txt"
    ).read_text(encoding="utf-8")

    # ---- 4) Add a new product: only the new chunk is embedded/upserted -----
    added_snapshot = _products(include_delta=True, beta_suffix=" Now with added niacinamide.")
    calls_before = embed.embedded_count
    added_report, _ = _run_sync(
        tmp_path,
        source,
        added_snapshot,
        embed,
        run_name="add",
        approved=True,
        backup_name="backup_add",
    )
    assert added_report["status"] == "APPLIED", added_report
    assert added_report["change_summary"]["added_chunks"] == [
        "products_delta_night_cream_chunk_0"
    ]
    assert added_report["change_summary"]["modified_chunks"] == []
    assert added_report["change_summary"]["removed_chunks"] == []
    assert added_report["isolated_index"]["embedded_chunks"] == 1
    assert added_report["apply_report"]["sync_report"]["embedded_chunks"] == 1
    after_add_ids = _live_ids(tmp_path)
    assert after_add_ids == initial_ids | {"products_delta_night_cream_chunk_0"}
    assert len(after_add_ids) == len(initial_ids) + 1
    added_doc = kb.read_collection_snapshot(
        tmp_path / "live_chroma", kb.COLLECTION_NAME
    )["products_delta_night_cream_chunk_0"]
    assert "Delta Night Cream" in added_doc["document"]
    assert added_doc["metadata"]["product_name"] == "Delta Night Cream"

    # ---- 5) Remove a page source: stale chunks/files are removed ----------
    modified_snapshot = _products(include_delta=True, beta_suffix=" Now with added niacinamide.")
    (source / "new.txt").unlink()
    calls_before = embed.embedded_count
    removed_page_report, _ = _run_sync(
        tmp_path,
        source,
        modified_snapshot,
        embed,
        run_name="remove_page",
        approved=True,
        backup_name="backup_remove_page",
    )
    assert removed_page_report["status"] == "APPLIED", removed_page_report
    assert "new_chunk_0" in removed_page_report["change_summary"]["removed_chunks"]
    assert removed_page_report["apply_report"]["sync_report"]["embedded_chunks"] == 0
    assert "new_chunk_0" not in _live_ids(tmp_path)
    assert "new.txt" not in {
        p.name for p in (tmp_path / "live_cleaned").glob("*.txt")
    }

    # Remove a product from the active snapshot: its stale chunk is deleted.
    alpha_free = (
        [p for p in modified_snapshot[0] if p["name"] != "Alpha Herbal Soap"],
        {},
    )
    report_remove_alpha, _ = _run_sync(
        tmp_path,
        source,
        alpha_free,
        embed,
        run_name="remove_alpha",
        approved=True,
        backup_name="backup_remove_alpha",
    )
    assert report_remove_alpha["status"] == "APPLIED", report_remove_alpha
    assert report_remove_alpha["change_summary"]["removed_chunks"] == [
        "products_alpha_herbal_soap_chunk_0"
    ]
    assert report_remove_alpha["apply_report"]["sync_report"]["embedded_chunks"] == 0
    assert "products_alpha_herbal_soap_chunk_0" not in _live_ids(tmp_path)
    assert "PRODUCT: Alpha Herbal Soap" not in (
        tmp_path / "live_cleaned" / "products.txt"
    ).read_text(encoding="utf-8")

    # ---- 6) Embedding failure during isolated sync leaves live untouched ---
    gamma_modified = _products(
        include_delta=True,
        beta_suffix=" Now with added niacinamide.",
        gamma_suffix=" Extra shine.",
    )
    gamma_modified = (
        [p for p in gamma_modified[0] if p["name"] != "Alpha Herbal Soap"],
        {},
    )
    before_failure = _state(tmp_path)
    failing_embed = TrackingEmbed()
    failing_embed.fail = True
    failed_isolated, _ = _run_sync(
        tmp_path,
        source,
        gamma_modified,
        failing_embed,
        run_name="isolated_fail",
    )
    assert failed_isolated["status"] == "FAIL"
    assert failed_isolated["stage"] == "isolated_index_or_verification"
    assert failed_isolated["live_kb_modified"] is False
    assert _state(tmp_path) == before_failure

    # ---- 7) Live-apply verification failure triggers automatic rollback ---
    before_auto_fail = _state(tmp_path)
    real_verify = kb.verify_staged_index

    def failing_live_verify(*args, **kwargs):
        if kwargs.get("allow_live"):
            return {"status": "FAIL", "errors": ["simulated live verification failure"]}
        return real_verify(*args, **kwargs)

    monkeypatch.setattr(kb, "verify_staged_index", failing_live_verify)
    auto_fail_report, _ = _run_sync(
        tmp_path,
        source,
        gamma_modified,
        embed,
        run_name="apply_fail",
        approved=True,
        backup_name="backup_apply_fail",
    )
    assert auto_fail_report["status"] == "FAIL_ROLLED_BACK", auto_fail_report
    assert auto_fail_report["rolled_back"] is True
    assert auto_fail_report["live_kb_modified"] is False
    assert (tmp_path / "backup_apply_fail" / "backup_manifest.json").exists()
    assert _state(tmp_path) == before_auto_fail
    rollback_report = json.loads(
        (tmp_path / "backup_apply_fail" / "auto_rollback_report.json").read_text(
            encoding="utf-8"
        )
    )
    assert rollback_report["restored"] is True
    monkeypatch.setattr(kb, "verify_staged_index", real_verify)
    # The raised failure is reported as rolled back; live is still usable.
    assert "products_alpha_herbal_soap_chunk_0" not in _live_ids(tmp_path)
    assert _live_ids(tmp_path)

    # ---- 8) Recovery after failures: a clean sync succeeds incrementally ---
    calls_before = embed.embedded_count
    recovered_report, _ = _run_sync(
        tmp_path,
        source,
        gamma_modified,
        embed,
        run_name="recover",
        approved=True,
        backup_name="backup_recover",
    )
    assert recovered_report["status"] == "APPLIED", recovered_report
    assert recovered_report["change_summary"]["modified_chunks"] == [
        "products_gamma_hair_oil_chunk_0"
    ]
    # The isolated index already contained the staged gamma update from the
    # failed approval attempt, so it is verified/reused with no re-embedding,
    # while the rolled-back live index receives exactly the one changed chunk.
    assert recovered_report["isolated_index"]["embedded_chunks"] == 0
    assert recovered_report["isolated_verification"]["status"] == "PASS"
    assert recovered_report["apply_report"]["sync_report"]["embedded_chunks"] == 1
    gamma_doc = kb.read_collection_snapshot(
        tmp_path / "live_chroma", kb.COLLECTION_NAME
    )["products_gamma_hair_oil_chunk_0"]
    assert "Extra shine" in gamma_doc["document"]

    # ---- 9) Manual rollback restores the pre-update backup -----------------
    before_final = _state(tmp_path)
    final_snapshot = _products(
        include_delta=True,
        beta_suffix=" Now with added niacinamide.",
        gamma_suffix=" Extra shine.",
        delta_suffix=" With chamomile.",
    )
    final_snapshot = (
        [p for p in final_snapshot[0] if p["name"] != "Alpha Herbal Soap"],
        {},
    )
    final_report, _ = _run_sync(
        tmp_path,
        source,
        final_snapshot,
        embed,
        run_name="final_modify",
        approved=True,
        backup_name="backup_final",
    )
    assert final_report["status"] == "APPLIED", final_report
    assert "With chamomile" in kb.read_collection_snapshot(
        tmp_path / "live_chroma", kb.COLLECTION_NAME
    )["products_delta_night_cream_chunk_0"]["document"]

    with pytest.raises(PermissionError):
        kb.rollback_live(
            tmp_path / "backup_final",
            confirm_rollback=False,
            approved_by="",
            live_cleaned_dir=tmp_path / "live_cleaned",
            live_chroma_dir=tmp_path / "live_chroma",
        )
    with pytest.raises(PermissionError):
        kb.rollback_live(
            tmp_path / "backup_final",
            confirm_rollback=True,
            approved_by="",
            live_cleaned_dir=tmp_path / "live_cleaned",
            live_chroma_dir=tmp_path / "live_chroma",
        )
    rollback = kb.rollback_live(
        tmp_path / "backup_final",
        confirm_rollback=True,
        approved_by="Test Owner",
        live_cleaned_dir=tmp_path / "live_cleaned",
        live_chroma_dir=tmp_path / "live_chroma",
    )
    assert rollback["status"] == "PASS"
    assert _state(tmp_path) == before_final
    assert "With chamomile" not in (
        tmp_path / "live_cleaned" / "products.txt"
    ).read_text(encoding="utf-8")


def test_duplicate_product_names_are_deduplicated_during_staging(tmp_path):
    source = _make_source(tmp_path)
    products, categories = _products()
    duplicate = dict(products[0])
    snapshot = (products + [duplicate], categories)
    staged = tmp_path / "staged_dup"
    manifest = kb.stage_kb(source, staged, products_snapshot=snapshot)
    assert len(manifest["live_products"]) == len(products)
    assert len(manifest["duplicates"]) == 1
    assert manifest["duplicates"][0]["name"] == "Alpha Herbal Soap"
    validation = kb.validate_staged(staged)
    assert validation["status"] == "PASS", validation
    assert validation["checks"]["product_names_unique"] is True
    plan = kb.chunk_plan_from_dir(staged)
    ids = [chunk_id for chunk_id, _, _ in plan]
    assert len(ids) == len(set(ids))
    assert sum(1 for chunk_id in ids if "alpha_herbal_soap" in chunk_id) == 1


def test_sync_guards_and_approval_requirements(tmp_path):
    source = _make_source(tmp_path)
    staged = tmp_path / "staged_guard"
    live_cleaned = tmp_path / "live_cleaned"
    live_chroma = tmp_path / "live_chroma"
    isolated = tmp_path / "isolated"

    with pytest.raises(ValueError):
        kb.sync_kb(
            source,
            live_cleaned,
            isolated,
            products_snapshot=_products(),
            live_cleaned_dir=live_cleaned,
            live_chroma_dir=live_chroma,
            embed_fn=_fake_embed,
        )
    with pytest.raises(ValueError):
        kb.sync_kb(
            source,
            staged,
            live_chroma,
            products_snapshot=_products(),
            live_cleaned_dir=live_cleaned,
            live_chroma_dir=live_chroma,
            embed_fn=_fake_embed,
        )
    assert not live_cleaned.exists()
    assert not live_chroma.exists()

    # All approvals set but no backup directory must fail before touching live.
    with pytest.raises(ValueError):
        kb.sync_kb(
            source,
            tmp_path / "staged_nobackup",
            isolated,
            backup_dir=None,
            approved_by="Test Owner",
            confirm_apply=True,
            confirm_live=True,
            products_snapshot=_products(),
            live_cleaned_dir=live_cleaned,
            live_chroma_dir=live_chroma,
            embed_fn=_fake_embed,
        )
    assert not live_cleaned.exists()
    assert not live_chroma.exists()

    # Approval without --confirm-live (or without approver) stays staged.
    pending, pending_staged = _run_sync(
        tmp_path, source, _products(), _fake_embed, run_name="approval_pending"
    )
    assert pending["status"] == "STAGED_PENDING_HUMAN_APPROVAL"
    assert not live_cleaned.exists()
    assert not live_chroma.exists()
    with pytest.raises(PermissionError):
        kb.apply_staged(
            pending_staged,
            tmp_path / "backup_denied",
            approved_by="Test Owner",
            confirm_apply=True,
            confirm_live=False,
            live_cleaned_dir=live_cleaned,
            live_chroma_dir=live_chroma,
            embed_fn=_fake_embed,
        )
    assert not (tmp_path / "backup_denied").exists()
    assert not live_cleaned.exists()
    assert not live_chroma.exists()
