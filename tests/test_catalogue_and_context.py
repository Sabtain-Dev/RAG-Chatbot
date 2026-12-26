"""Catalogue-wide follow-up resolution and live-product authority (B1/B2/B4/B5)."""
from decimal import Decimal
from unittest.mock import patch

import pytest

from app.chatbot.product_catalog import (
    CatalogSnapshot,
    LiveProduct,
    ProductEntity,
    ProductMatcher,
    format_money,
    get_live_catalog,
)
from app.chatbot.rag_service import (
    Resolution,
    RAGService,
    _build_context,
    _sanitize_kb_document,
)

service = RAGService()


def _product(key, name, price, original=None, stock=10, category="Skincare"):
    return LiveProduct(
        key=key,
        name=name,
        price=Decimal(str(price)) if price is not None else None,
        original_price=Decimal(str(original)) if original is not None else None,
        discount_percent=None,
        stock=stock,
        in_stock=stock > 0,
        category=category,
    )


def _matcher_and_snapshot():
    products = (
        _product("lume luxe beauty cream", "Lume Luxe Beauty Cream", "1530", "1800", category="Skincare"),
        _product("lume luxe beauty serum", "Lume Luxe Beauty Serum", "1440", "1600", category="Skincare"),
        _product("lume luxe hair oil", "Lume Luxe Hair Oil", "1800", None, category="Haircare"),
        _product("lumeluxe herbal shampoo", "LumeLuxe Herbal Shampoo", "1200", None, category="Haircare"),
    )
    snapshot = CatalogSnapshot(available=True, products=products, checked_at=0.0)
    entities = [
        ProductEntity(
            key=p.key,
            name=p.name,
            category=p.category,
            live=p,
            aliases={p.key, "cream" if "cream" in p.key else p.key, "serum" if "serum" in p.key else p.key,
                     "hair oil" if "hair oil" in p.key else p.key, "shampoo" if "shampoo" in p.key else p.key},
        )
        for p in products
    ]
    return ProductMatcher(entities), snapshot


def _history(*contents):
    history = []
    for i, (role, content) in enumerate(contents):
        history.append({"role": role, "content": content})
    return history


def test_pronoun_follow_up_resolves_previous_product():
    matcher, snapshot = _matcher_and_snapshot()
    history = _history(
        ("user", "What is the price of Lume Luxe Hair Oil?"),
        ("assistant", "The current price of Lume Luxe Hair Oil is Rs.1,800."),
    )
    resolution = service._resolve_request("How much is it?", history, matcher)
    assert resolution.clarify is None
    assert resolution.products == ["lume luxe hair oil"]
    answer, found = service._structured_answer("How much is it?", resolution, snapshot, matcher)
    assert found is True
    assert "Lume Luxe Hair Oil" in answer
    assert "Rs.1,800" in answer


def test_switching_product_inherits_previous_price_intent():
    matcher, snapshot = _matcher_and_snapshot()
    history = _history(
        ("user", "What is the price of Lume Luxe Hair Oil?"),
        ("assistant", "The current price of Lume Luxe Hair Oil is Rs.1,800."),
    )
    resolution = service._resolve_request("What about the shampoo?", history, matcher)
    assert resolution.products == ["lumeluxe herbal shampoo"]
    assert resolution.intent_text
    answer, found = service._structured_answer("What about the shampoo?", resolution, snapshot, matcher)
    assert found is True
    assert "LumeLuxe Herbal Shampoo" in answer
    assert "Rs.1,200" in answer


def test_multiple_product_comparison():
    matcher, snapshot = _matcher_and_snapshot()
    resolution = service._resolve_request(
        "Compare the hair oil and the beauty serum", [], matcher
    )
    assert set(resolution.products) == {"lume luxe hair oil", "lume luxe beauty serum"}
    answer, found = service._structured_answer(
        "Compare the hair oil and the beauty serum", resolution, snapshot, matcher
    )
    assert found is True
    assert "Rs.1,800" in answer and "Rs.1,440" in answer
    assert "Lume Luxe Hair Oil costs more." in answer


def test_ambiguous_product_reference_asks_for_clarification():
    products = (
        _product("cream a", "Herbal Cream A", "100", category="Skincare"),
        _product("cream b", "Herbal Cream B", "200", category="Skincare"),
        _product("cream c", "Herbal Cream C", "300", category="Skincare"),
        _product("serum", "Herbal Serum", "400", category="Skincare"),
    )
    snapshot = CatalogSnapshot(available=True, products=products, checked_at=0.0)
    matcher = ProductMatcher(
        [
            ProductEntity(
                key=p.key,
                name=p.name,
                category=p.category,
                live=p,
                aliases={p.key, "herbal cream", "cream"} if "cream" in p.key else {p.key, "serum"},
            )
            for p in products
        ]
    )
    resolution = service._resolve_request("How much is the cream?", [], matcher)
    assert resolution.clarify is not None
    assert "Which product do you mean" in resolution.clarify
    assert "Herbal Cream A" in resolution.clarify


@pytest.mark.parametrize(
    "message",
    [
        "Which serum is better for acne-prone skin?",
        "Which soap is suitable for oily skin?",
    ],
)
def test_suitability_question_bypasses_generic_alias_clarification(message):
    products = (
        _product("acne serum", "Acne Serum", "1440", category="Skincare"),
        _product("hyaluronic serum", "Hyaluronic Serum", "1440", category="Skincare"),
        _product("charcoal herbal soap", "Charcoal Herbal Soap", "600", category="Herbal Soap"),
        _product("multani mitti herbal soap", "Multani Mitti Herbal Soap", "600", category="Herbal Soap"),
    )
    matcher = ProductMatcher(
        [
            ProductEntity(
                key=p.key,
                name=p.name,
                category=p.category,
                live=p,
                aliases={p.key, "serum" if "serum" in p.key else "soap"},
            )
            for p in products
        ]
    )
    resolution = service._resolve_request(message, [], matcher)
    assert resolution.clarify is None
    assert len(resolution.products) >= 2


def test_unknown_specific_product_does_not_ask_about_generic_soap_alias():
    products = (
        _product("acne herbal soap", "Acne Herbal Soap", "600", category="Herbal Soap"),
        _product("charcoal herbal soap", "Charcoal Herbal Soap", "600", category="Herbal Soap"),
    )
    matcher = ProductMatcher(
        [
            ProductEntity(
                key=p.key,
                name=p.name,
                category=p.category,
                live=p,
                aliases={p.key, "soap"},
            )
            for p in products
        ]
    )
    resolution = service._resolve_request(
        "What is the price of Vitamin C Herbal Soap?", [], matcher
    )
    assert resolution.clarify is None
    assert resolution.products == []
    assert "Vitamin C Herbal Soap" in resolution.query


def test_net_weight_question_uses_retrieval_not_price_only_answer():
    matcher, snapshot = _matcher_and_snapshot()
    resolution = service._resolve_request(
        "What is the price and net weight of Lume Luxe Beauty Cream?",
        [],
        matcher,
    )
    assert service._structured_answer(
        "What is the price and net weight of Lume Luxe Beauty Cream?",
        resolution,
        snapshot,
        matcher,
    ) is None


def test_benefit_answer_uses_alternate_product_name_in_kb():
    product = _product(
        "lume luxe beauty cream",
        "Lume Luxe Beauty Cream",
        "1530",
        "1800",
        category="Skincare",
    )
    matcher = ProductMatcher(
        [
            ProductEntity(
                key=product.key,
                name=product.name,
                category=product.category,
                live=product,
                aliases={
                    product.key,
                    "beauty cream",
                    "cream",
                    "lume luxe whitening cream",
                },
            )
        ]
    )
    documents = [
        {
            "document": (
                "Lume Luxe Whitening Cream helps brighten skin, improve uneven "
                "skin tone, and reduce dark spots."
            )
        }
    ]
    resolution = Resolution(
        query="benefits of Lume Luxe Beauty Cream",
        products=[product.key],
    )
    answer = service._benefit_answer(
        "What are the benefits of Lume Luxe Beauty Cream?",
        resolution,
        documents,
        matcher,
    )
    assert answer is not None
    assert "Lume Luxe Beauty Cream" in answer
    assert "brighten skin" in answer


def test_ordinal_and_other_reference():
    matcher, snapshot = _matcher_and_snapshot()
    history = _history(
        ("user", "Compare Lume Luxe Hair Oil and LumeLuxe Herbal Shampoo"),
        ("assistant", "Here are Lume Luxe Hair Oil and LumeLuxe Herbal Shampoo."),
    )
    second = service._resolve_request("What about the second one?", history, matcher)
    assert second.products == ["lumeluxe herbal shampoo"]
    other = service._resolve_request("And the other one?", history, matcher)
    # latest assistant turn mentions both, so "other" is ambiguous and asks.
    assert other.clarify is not None
    history2 = _history(
        ("user", "Tell me about Lume Luxe Hair Oil"),
        ("assistant", "Lume Luxe Hair Oil is a hair care product."),
    )
    # Only one product in history: "other" should ask which other product.
    other2 = service._resolve_request("What about the other one?", history2, matcher)
    assert other2.clarify is not None


def test_history_question_answers_from_history():
    matcher, _ = _matcher_and_snapshot()
    history = _history(
        ("user", "Tell me about the beauty serum"),
        ("assistant", "Lume Luxe Beauty Serum is a serum."),
    )
    answer = service._answer_history_question(history, matcher)
    assert "Lume Luxe Beauty Serum" in answer


@pytest.mark.parametrize(
    "answer",
    [
        "I couldn't find any information on a Vitamin C Herbal Soap.",
        "I could not find that in the store data provided.",
        "That product is not listed in the active catalogue.",
        "I don't have that information, please contact support.",
    ],
)
def test_unavailable_answers_drop_sources_flag(answer):
    assert service._answer_is_unavailable(answer) is True


def test_unavailable_llm_answer_is_not_labeled_as_sourced():
    from app.chatbot import rag_service as module
    from app.models.chat import ChatRequest

    matcher, snapshot = _matcher_and_snapshot()
    with patch.object(module, "get_live_catalog", return_value=snapshot), \
         patch.object(module, "build_matcher", return_value=matcher), \
         patch.object(module, "retrieve", return_value=[{"document": "some text", "distance": 0.2, "metadata": {"source": "page", "page": "about"}}]), \
         patch.object(module, "generate", return_value="I couldn't find any information about that in the store data."):
        response = service.ask(ChatRequest(message="Tell me about something odd", session_id="unavail-1"))
    assert response.sources_found is False
    assert "couldn't find" in response.answer.lower()


def test_catalogue_listing_and_category_filter():
    matcher, snapshot = _matcher_and_snapshot()
    resolution = service._resolve_request("What hair care products do you have?", [], matcher)
    answer, found = service._structured_answer(
        "What hair care products do you have?", resolution, snapshot, matcher
    )
    assert found is True
    assert "Lume Luxe Hair Oil" in answer
    assert "LumeLuxe Herbal Shampoo" in answer
    assert "Lume Luxe Beauty Cream" not in answer
    assert "Rs.1,800" in answer


# ---- B4/B5: live Mongo data is authoritative; stale KB values stripped ---


def test_live_catalogue_price_wins_and_stale_kb_price_is_removed():
    matcher, snapshot = _matcher_and_snapshot()
    resolution = Resolution(query="cream", products=["lume luxe beauty cream"])
    answer, found = service._structured_answer(
        "What is the price of the beauty cream?", resolution, snapshot, matcher
    )
    assert found is True
    assert "Rs.1,530" in answer
    assert "Original price: Rs.1,800" in answer
    assert "Rs.600" not in answer

    sanitized = _sanitize_kb_document(
        "PRODUCT: Lume Luxe Beauty Cream\nPrice: Rs.600.00\nAvailability: In Stock\n"
        "Description: A cream that costs Rs.600 and is In Stock."
    )
    assert "600" not in sanitized
    assert "Availability: In Stock" not in sanitized
    assert "[price omitted]" in sanitized
    assert "[availability omitted]" in sanitized


def test_kb_or_inactive_product_cannot_report_stale_price():
    matcher, snapshot = _matcher_and_snapshot()
    resolution = Resolution(query="soap", products=["kb:vitamin c herbal soap"])
    # Simulate a KB-only product name not present in the live catalogue.
    matcher.by_key["kb:vitamin c herbal soap"] = ProductEntity(
        key="kb:vitamin c herbal soap", name="Vitamin C Herbal Soap", category="Herbal Soap"
    )
    answer, found = service._structured_answer(
        "What is the price of Vitamin C Herbal Soap?", resolution, snapshot, matcher
    )
    assert found is False
    assert "not listed in the active live product catalogue" in answer
    assert "600" not in answer


def test_unavailable_live_catalogue_states_cannot_verify():
    unavailable = CatalogSnapshot(available=False, products=(), checked_at=0.0, error="timeout")
    matcher, _ = _matcher_and_snapshot()
    resolution = Resolution(query="hair oil", products=["lume luxe hair oil"])
    answer, found = service._structured_answer(
        "What is the price of Lume Luxe Hair Oil?", resolution, unavailable, matcher
    )
    assert found is False
    assert "can't verify" in answer.lower()
    assert "Rs.1,800" not in answer


def test_bounded_context_starts_with_live_and_is_capped():
    matcher, snapshot = _matcher_and_snapshot()
    live = service._build_live_block(snapshot, matcher, ["lume luxe beauty cream"], [])
    docs = [
        {"document": "word " * 500, "distance": 0.1, "metadata": {"source": "page", "page": "about"}}
        for _ in range(10)
    ]
    context = _build_context(docs, live)
    assert context.startswith("LIVE CATALOGUE")
    assert len(context) <= 6000 + len(live) + 100
    assert "[price omitted]" in context or "word" in context


def test_broader_retrieval_retry_runs_once_when_first_retrieval_empty():
    from app.chatbot import rag_service as module

    calls = []

    def fake_retrieve(query, top_k=5, distance_threshold=None, broader=False):
        calls.append({"query": query, "top_k": top_k, "broader": broader})
        if broader:
            return [{"document": "broader result", "distance": 0.8, "metadata": {}}]
        return []

    with patch.object(module, "retrieve", side_effect=fake_retrieve):
        docs = service._retrieve_with_retry("unmatched question")

    assert len(calls) == 2
    assert calls[0]["broader"] is False
    assert calls[1]["broader"] is True
    assert calls[1]["top_k"] >= 8
    assert docs and docs[0]["document"] == "broader result"


def test_broader_retrieval_retry_stops_after_one_retry_and_falls_back():
    from app.chatbot import rag_service as module
    from app.models.chat import ChatRequest

    matcher, snapshot = _matcher_and_snapshot()
    with patch.object(module, "retrieve", return_value=[]) as mock_retrieve:
        docs = service._retrieve_with_retry("nothing similar")
    assert mock_retrieve.call_count == 2
    assert docs == []

    with patch.object(module, "get_live_catalog", return_value=snapshot), \
         patch.object(module, "build_matcher", return_value=matcher), \
         patch.object(module, "retrieve", return_value=[]) as mock_retrieve:
        prepared = service._prepare(ChatRequest(message="Tell me about delivery to Mars", session_id="fallback-1"))
    assert mock_retrieve.call_count == 2
    assert prepared.kind == "answer"
    assert prepared.sources_found is False
    assert "couldn't find" in prepared.answer.lower()
    assert "rephrasing" in prepared.answer.lower()
    assert "contact" in prepared.answer.lower()


# ---- Real Mongo connectivity (integration) -------------------------------


def test_real_live_catalogue_from_mongodb():
    snapshot = get_live_catalog()
    if not snapshot.available:
        pytest.skip(f"MongoDB not available in this environment: {snapshot.error}")
    names = {p.name for p in snapshot.products}
    assert "Lume Luxe Beauty Cream" in names
    assert "Lume Luxe Beauty Serum" in names
    assert "Lume Luxe Hair Oil" in names
    assert "LumeLuxe Herbal Shampoo" in names
    assert all(p.price is not None and p.price > 0 for p in snapshot.products)
    assert all(p.category in ("Skincare", "Haircare") for p in snapshot.products)
    cream = next(p for p in snapshot.products if p.name == "Lume Luxe Beauty Cream")
    assert format_money(cream.price) == "Rs.1,530"
    assert format_money(cream.original_price) == "Rs.1,800"
