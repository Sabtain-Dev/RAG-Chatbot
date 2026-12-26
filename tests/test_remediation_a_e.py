"""Focused regression tests for remediation Problems A-E (backend side)."""
from __future__ import annotations

import json
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.chatbot import generator as generator_module
from app.chatbot import rag_service as rag_module
from app.chatbot.generator import (
    GenerationError,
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
    ProductEntity,
    ProductMatcher,
)
from app.chatbot.rag_service import Prepared, RAGService, _build_context
from app.core.config import CONTACT_INFO, GROQ_MAX_TOKENS, WHATSAPP_CHAT_URL
from app.core.rate_limit import limiter
from app.main import FRIENDLY_SERVER_ERROR, app
from app.models.chat import ChatRequest
from decimal import Decimal

ID = "64b7f0c2a1b2c3d4e5f60718"
API_BASE_URL = "https://wa.me/923316640555?text=Hello!%20I%20would%20like%20to%20place%20an%20order.%20Please%20guide%20me%20with%20the%20details."

service = RAGService()


@pytest.fixture
def api_client():
    limiter.reset()
    client = TestClient(app)
    yield client
    limiter.reset()


def _session():
    return f"remediation-{uuid.uuid4().hex[:12]}"


def _live_product(key, name, price="1500", original=None, category="Skincare"):
    return LiveProduct(
        key=key,
        name=name,
        price=Decimal(price),
        original_price=Decimal(original) if original is not None else None,
        discount_percent=None,
        stock=5,
        in_stock=True,
        category=category,
    )


def _matcher_snapshot(products=None):
    if products is None:
        products = (
            _live_product("hyaluronic serum", "Hyaluronic Serum", "1440", "1600"),
            _live_product("lume luxe hair oil", "Lume Luxe Hair Oil", "1800", category="Haircare"),
        )
    snapshot = CatalogSnapshot(available=True, products=tuple(products), checked_at=0.0)
    entities = []
    for p in products:
        head = p.key.split()[-1]
        entities.append(
            ProductEntity(
                key=p.key,
                name=p.name,
                category=p.category,
                live=p,
                aliases={p.key, head},
            )
        )
    return ProductMatcher(entities), snapshot


def _stream_events(request):
    return list(service.stream(request))


def _tokens(events):
    return "".join(e["content"] for e in events if e.get("type") == "token")


class _FakeCompletions:
    def __init__(self, response=None, chunks=None):
        self.response = response
        self.chunks = chunks or []
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if kwargs.get("stream"):
            return iter(self.chunks)
        return self.response


class _FakeClient:
    def __init__(self, response=None, chunks=None):
        self.completions = _FakeCompletions(response=response, chunks=chunks)
        self.chat = SimpleNamespace(completions=self.completions)


def _no_rate_limit():
    return patch.object(generator_module._rate_limiter, "wait_for_slot")


# ---------------------------------------------------------------------------
# Problem A: sources_found only when supporting evidence is actually used
# ---------------------------------------------------------------------------
def test_a_no_retrieved_evidence_is_unsourced_in_ask_and_stream():
    matcher, snapshot = _matcher_snapshot()
    with patch.object(rag_module, "get_live_catalog", return_value=snapshot), \
         patch.object(rag_module, "build_matcher", return_value=matcher), \
         patch.object(rag_module, "retrieve", return_value=[]), \
         patch.object(rag_module, "generate") as mock_generate:
        response = service.ask(
            ChatRequest(message="Tell me about international shipping to Mars", session_id=_session())
        )
        assert response.sources_found is False
        assert "couldn't find" in response.answer.lower()
        mock_generate.assert_not_called()

        events = _stream_events(
            ChatRequest(message="Tell me about international shipping to Mars", session_id=_session())
        )
        assert [e["type"] for e in events] == ["meta", "token", "done"]
        assert events[0]["sources_found"] is False
        assert "couldn't find" in _tokens(events).lower()
        mock_generate.assert_not_called()


def test_a_unrelated_or_unavailable_llm_answer_is_not_labeled_sourced():
    matcher, snapshot = _matcher_snapshot()
    docs = [
        {
            "document": "LumeLuxe privacy policy and general store information.",
            "distance": 0.2,
            "metadata": {"source": "page", "page": "about"},
        }
    ]
    refusal = "I couldn't find any information about that in the LumeLuxe store information."
    with patch.object(rag_module, "get_live_catalog", return_value=snapshot), \
         patch.object(rag_module, "build_matcher", return_value=matcher), \
         patch.object(rag_module, "retrieve", return_value=docs), \
         patch.object(rag_module, "generate", return_value=refusal):
        response = service.ask(
            ChatRequest(message="Tell me about an unrelated topic", session_id=_session())
        )
        assert response.sources_found is False

    def fake_stream(question, context, history=None):
        yield "I couldn't find "
        yield "any information about that in the LumeLuxe store information."

    with patch.object(rag_module, "get_live_catalog", return_value=snapshot), \
         patch.object(rag_module, "build_matcher", return_value=matcher), \
         patch.object(rag_module, "retrieve", return_value=docs), \
         patch.object(rag_module, "generate_stream", side_effect=fake_stream):
        events = _stream_events(
            ChatRequest(message="Tell me about an unrelated topic", session_id=_session())
        )
    metas = [e for e in events if e["type"] == "meta"]
    assert metas and all(m["sources_found"] is False for m in metas)
    assert events[-1] == {"type": "done"}
    assert "couldn't find" in _tokens(events).lower()


def test_out_of_scope_creative_request_is_answered_without_llm():
    with patch.object(rag_module, "get_live_catalog") as live_catalog:
        prepared = service._prepare(
            ChatRequest(message="Write me a poem about cats.", session_id=_session())
        )
    live_catalog.assert_not_called()
    assert prepared.kind == "answer"
    assert "LumeLuxe products" in prepared.answer
    assert "poem" not in prepared.answer.lower()


def test_a_relevant_evidence_used_marks_sourced_and_stream_meta_gates_until_final():
    matcher, snapshot = _matcher_snapshot()
    docs = [
        {
            "document": "LumeLuxe delivers across Pakistan within 3-5 working days.",
            "distance": 0.18,
            "metadata": {"source": "page", "page": "homepage"},
        }
    ]
    answer = "LumeLuxe delivers across Pakistan within 3-5 working days."
    with patch.object(rag_module, "get_live_catalog", return_value=snapshot), \
         patch.object(rag_module, "build_matcher", return_value=matcher), \
         patch.object(rag_module, "retrieve", return_value=docs), \
         patch.object(rag_module, "generate", return_value=answer):
        response = service.ask(
            ChatRequest(message="How long does delivery take?", session_id=_session())
        )
        assert response.sources_found is True
        assert response.answer == answer

    def fake_stream(question, context, history=None):
        assert "LumeLuxe delivers across Pakistan" in context
        yield "LumeLuxe delivers "
        yield "across Pakistan within 3-5 working days."

    with patch.object(rag_module, "get_live_catalog", return_value=snapshot), \
         patch.object(rag_module, "build_matcher", return_value=matcher), \
         patch.object(rag_module, "retrieve", return_value=docs), \
         patch.object(rag_module, "generate_stream", side_effect=fake_stream):
        events = _stream_events(
            ChatRequest(message="How long does delivery take?", session_id=_session())
        )
    assert [e["type"] for e in events] == ["meta", "token", "token", "meta", "done"]
    # Provisional first meta is false; final meta becomes true only after tokens.
    assert events[0]["sources_found"] is False
    assert events[-2]["sources_found"] is True
    assert events[-1] == {"type": "done"}
    assert _tokens(events) == answer


def test_a_structured_answer_sources_flag_and_stream_meta():
    matcher, snapshot = _matcher_snapshot()
    with patch.object(rag_module, "get_live_catalog", return_value=snapshot), \
         patch.object(rag_module, "build_matcher", return_value=matcher):
        response = service.ask(
            ChatRequest(
                message="What is the price of Hyaluronic Serum?", session_id=_session()
            )
        )
        assert response.sources_found is True
        assert "Rs.1,440" in response.answer

        events = _stream_events(
            ChatRequest(
                message="What is the price of Hyaluronic Serum?", session_id=_session()
            )
        )
    assert events[0]["type"] == "meta"
    assert events[0]["sources_found"] is True
    assert events[-1] == {"type": "done"}
    assert "Rs.1,440" in _tokens(events)

    unavailable = CatalogSnapshot(available=False, products=(), checked_at=0.0)
    with patch.object(rag_module, "get_live_catalog", return_value=unavailable), \
         patch.object(rag_module, "build_matcher", return_value=matcher):
        response = service.ask(
            ChatRequest(
                message="What is the price of Hyaluronic Serum?", session_id=_session()
            )
        )
        assert response.sources_found is False
        events = _stream_events(
            ChatRequest(
                message="What is the price of Hyaluronic Serum?", session_id=_session()
            )
        )
    assert [e for e in events if e["type"] == "meta"][0]["sources_found"] is False
    assert all(e["sources_found"] is False for e in events if e["type"] == "meta")


# ---------------------------------------------------------------------------
# Problem C: no internal product/database IDs in customer output
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "text",
    [
        f"Product ObjectId('{ID}') is available.",
        f'Product ObjectId("{ID}") is available.',
        f"See product_{ID} for details.",
        f"See product_{ID} and product_abc123 nearby.",
        f"Raw identifier {ID} should disappear.",
        f"ObjectId({ID})",
        f"See https://lumeluxe.pk/product/{ID} for details.",
    ],
)
def test_c_redact_internal_ids_removes_all_identifier_forms(text):
    cleaned = redact_internal_ids(text)
    assert ID not in cleaned
    assert "objectid" not in cleaned.lower()
    assert "product_" not in cleaned
    assert "()" not in cleaned


def test_c_redact_preserves_customer_facing_text_names_prices_urls():
    text = (
        "Hyaluronic Serum costs Rs.1,440 (original price Rs.1,600). "
        "Visit https://lumeluxe.pk or chat at " + WHATSAPP_CHAT_URL
    )
    assert redact_internal_ids(text) == text


def test_c_stream_redactor_handles_ids_split_across_tokens_without_losing_text():
    text = (
        f"Alpha product_{ID} and ObjectId('{ID}') are safe. "
        f"Beta {ID} details remain. Trailing cafe added product"
    )
    redactor = StreamRedactor()
    pieces = []
    # Character-by-character streaming is the strictest split case.
    for char in text:
        piece = redactor.feed(char)
        if piece:
            pieces.append(piece)
            assert ID not in piece
    flushed = redactor.flush()
    if flushed:
        pieces.append(flushed)
    streamed = "".join(pieces)
    assert ID not in streamed
    assert "objectid" not in streamed.lower()
    assert "product_" not in streamed
    expected_words = " ".join(redact_internal_ids(text).split())
    actual_words = " ".join(streamed.split())
    assert actual_words == expected_words
    assert len(pieces) > 3  # progressive output, not buffered until the end


def test_c_stream_redactor_releases_trailing_hex_like_words_on_flush():
    redactor = StreamRedactor()
    early = redactor.feed("The added cafe")
    # "added"/"cafe" are valid hex sequences and may be held briefly, but must
    # be released intact when the stream ends.
    combined = early + redactor.flush()
    assert combined == "The added cafe"


def test_c_context_and_answers_hide_ids_in_ask_and_stream():
    matcher, snapshot = _matcher_snapshot()
    docs = [
        {
            "document": f"Product detail ObjectId('{ID}') product_{ID} is gentle.",
            "distance": 0.2,
            "metadata": {"source": "page", "page": f"product_{ID}"},
        },
        {
            "document": "Hyaluronic Serum hydrates skin.",
            "distance": 0.25,
            "metadata": {
                "source": "product",
                "product_name": "Hyaluronic Serum",
                "category": "Skincare",
            },
        },
    ]
    generated_answer = f"Hyaluronic Serum uses {ID} and product_{ID} for gentle care."
    captured_contexts = []

    def fake_generate(question, context, history=None):
        captured_contexts.append(context)
        return generated_answer

    with patch.object(rag_module, "get_live_catalog", return_value=snapshot), \
         patch.object(rag_module, "build_matcher", return_value=matcher), \
         patch.object(rag_module, "retrieve", return_value=docs), \
         patch.object(rag_module, "generate", side_effect=fake_generate):
        session_id = _session()
        response = service.ask(
            ChatRequest(message="Tell me about Hyaluronic Serum", session_id=session_id)
        )
    assert captured_contexts and ID not in captured_contexts[0]
    assert "product_" not in captured_contexts[0]
    assert "Page: Product details" in captured_contexts[0]
    assert "Hyaluronic Serum" in response.answer
    assert "gentle care" in response.answer
    assert ID not in response.answer
    assert "product_" not in response.answer
    assert all(ID not in turn["content"] for turn in memory.get_history(session_id))

    def split_stream(question, context, history=None):
        yield "Hyaluronic "
        yield "Serum uses Object"
        yield "Id('"
        yield ID[:10]
        yield ID[10:]
        yield "') and product_"
        yield ID
        yield " for gentle care."

    with patch.object(rag_module, "get_live_catalog", return_value=snapshot), \
         patch.object(rag_module, "build_matcher", return_value=matcher), \
         patch.object(rag_module, "retrieve", return_value=docs), \
         patch.object(rag_module, "generate_stream", side_effect=split_stream):
        events = _stream_events(
            ChatRequest(message="Tell me about Hyaluronic Serum", session_id=_session())
        )
    serialized = json.dumps(events)
    assert ID not in serialized
    assert "product_" not in serialized
    assert "objectid" not in serialized.lower()
    streamed_text = _tokens(events)
    assert "Hyaluronic Serum uses" in streamed_text
    assert "for gentle care." in streamed_text
    assert events[-1] == {"type": "done"}


def test_c_build_context_redacts_product_metadata_identifiers():
    context = _build_context(
        [
            {
                "document": f"Description for product_{ID}.",
                "metadata": {
                    "source": "product",
                    "product_name": f"Hyaluronic Serum {ID}",
                    "category": f"Skincare product_{ID}",
                },
            }
        ]
    )
    assert ID not in context
    assert "product_" not in context
    assert "Hyaluronic Serum" in context
    assert "Skincare" in context


# ---------------------------------------------------------------------------
# Problem D: genuine completion, truncation handling, no lost stream text
# ---------------------------------------------------------------------------
def test_d_config_max_tokens_is_moderate_env_configurable_cap():
    assert GROQ_MAX_TOKENS >= 200
    assert 350 < GROQ_MAX_TOKENS <= 2000


def test_d_non_stream_generate_requires_stop_finish_and_uses_token_cap():
    response = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content="A complete answer."),
                finish_reason="stop",
            )
        ]
    )
    fake = _FakeClient(response=response)
    with patch.object(generator_module, "client", fake), _no_rate_limit():
        assert generate("question", "context") == "A complete answer."
    kwargs = fake.completions.calls[0]
    assert kwargs["max_tokens"] == GROQ_MAX_TOKENS
    assert kwargs.get("stream") is not True


@pytest.mark.parametrize("finish_reason", ["length", None, "content_filter", "tool_calls"])
def test_d_non_stream_rejects_incomplete_or_truncated_generation(finish_reason):
    response = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content="Partial valid text"),
                finish_reason=finish_reason,
            )
        ]
    )
    fake = _FakeClient(response=response)
    with patch.object(generator_module, "client", fake), _no_rate_limit():
        with pytest.raises(IncompleteGenerationError) as exc_info:
            generate("question", "context")
    assert exc_info.value.partial == "Partial valid text"


def test_d_non_stream_rejects_empty_choices_and_empty_content():
    fake = _FakeClient(response=SimpleNamespace(choices=[]))
    with patch.object(generator_module, "client", fake), _no_rate_limit():
        with pytest.raises(GenerationError):
            generate("question", "context")
    empty_content = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content="   "), finish_reason="stop"
            )
        ]
    )
    fake = _FakeClient(response=empty_content)
    with patch.object(generator_module, "client", fake), _no_rate_limit():
        with pytest.raises(GenerationError):
            generate("question", "context")


def _chunk(content=None, finish_reason=None, choices=True):
    if not choices:
        return SimpleNamespace(choices=[])
    delta = SimpleNamespace(content=content)
    return SimpleNamespace(
        choices=[SimpleNamespace(delta=delta, finish_reason=finish_reason)]
    )


def test_d_stream_only_completes_on_explicit_stop_and_ignores_empty_chunks():
    chunks = [
        _chunk(choices=False),
        _chunk("Hello "),
        _chunk("world"),
        _chunk(None, finish_reason="stop"),
    ]
    fake = _FakeClient(chunks=chunks)
    with patch.object(generator_module, "client", fake), _no_rate_limit():
        tokens = list(generate_stream("question", "context"))
    assert tokens == ["Hello ", "world"]
    assert fake.completions.calls[0]["stream"] is True
    assert fake.completions.calls[0]["max_tokens"] == GROQ_MAX_TOKENS


@pytest.mark.parametrize("finish_reason", ["length", None])
def test_d_stream_truncated_or_missing_finish_raises_after_partial(finish_reason):
    chunks = [_chunk("Partial "), _chunk("valid text")]
    if finish_reason is not None:
        chunks.append(_chunk(None, finish_reason=finish_reason))
    fake = _FakeClient(chunks=chunks)
    collected = []
    with patch.object(generator_module, "client", fake), _no_rate_limit():
        iterator = generate_stream("question", "context")
        with pytest.raises(IncompleteGenerationError):
            while True:
                try:
                    collected.append(next(iterator))
                except StopIteration:
                    break
    assert collected == ["Partial ", "valid text"]


def _prepared_generate(session_id):
    return Prepared(
        session_id=session_id,
        kind="generate",
        question="Question",
        context="Context",
        history=[],
        sources_found=True,
    )


def test_d_ask_incomplete_returns_partial_with_interruption_marker_not_sourced():
    session_id = _session()
    with patch.object(
        service,
        "_prepare",
        return_value=_prepared_generate(session_id),
    ), patch.object(
        rag_module,
        "generate",
        side_effect=IncompleteGenerationError("length", partial=f"Valid partial {ID}"),
    ):
        response = service.ask(ChatRequest(message="Question", session_id=session_id))
    assert response.sources_found is False
    assert "Valid partial" in response.answer
    assert ID not in response.answer
    assert "interrupted" in response.answer.lower()
    assert "incomplete" in response.answer.lower()


def test_d_stream_incomplete_and_error_never_emit_done():
    session_id = _session()

    def partial_then_fail(question, context, history=None):
        yield "First valid "
        yield "partial text"
        raise IncompleteGenerationError("length")

    with patch.object(
        service, "_prepare", return_value=_prepared_generate(session_id)
    ), patch.object(rag_module, "generate_stream", side_effect=partial_then_fail):
        events = _stream_events(ChatRequest(message="Question", session_id=session_id))
    assert "done" not in [e["type"] for e in events]
    assert events[-1]["type"] == "error"
    assert "interrupted" in events[-1]["content"].lower()
    assert _tokens(events) == "First valid partial text"
    assert all(e["sources_found"] is False for e in events if e["type"] == "meta")

    def hard_failure(question, context, history=None):
        raise RuntimeError("provider down")

    with patch.object(
        service, "_prepare", return_value=_prepared_generate(session_id)
    ), patch.object(rag_module, "generate_stream", side_effect=hard_failure):
        events = _stream_events(ChatRequest(message="Question", session_id=session_id))
    assert "done" not in [e["type"] for e in events]
    assert events[-1]["type"] == "error"
    assert WHATSAPP_CHAT_URL in events[-1]["content"]
    assert "provider down" not in events[-1]["content"]


def test_e_interrupted_stream_with_partial_contact_info_still_gets_whatsapp_link():
    session_id = _session()

    def partial_contact_then_fail(question, context, history=None):
        nl = chr(10)
        yield "Need more help?" + nl
        yield "Website: https://lumeluxe.pk" + nl
        yield "Phone: +92 331 6640555"
        raise IncompleteGenerationError("length")

    with patch.object(
        service, "_prepare", return_value=_prepared_generate(session_id)
    ), patch.object(
        rag_module, "generate_stream", side_effect=partial_contact_then_fail
    ):
        events = _stream_events(ChatRequest(message="Question", session_id=session_id))
    assert events[-1]["type"] == "error"
    assert "done" not in [e["type"] for e in events]
    streamed = _tokens(events)
    assert "https://lumeluxe.pk" in streamed
    assert streamed.count(WHATSAPP_CHAT_URL) == 1
    assert "+92 331 6640555" in streamed


def test_d_stream_endpoint_contract_complete_and_incomplete(api_client):
    matcher, snapshot = _matcher_snapshot()
    docs = [
        {
            "document": "LumeLuxe delivers across Pakistan within 3-5 working days.",
            "distance": 0.2,
            "metadata": {"source": "page", "page": "homepage"},
        }
    ]

    def complete_stream(question, context, history=None):
        yield "Delivered "
        yield "fast."

    with patch.object(rag_module, "get_live_catalog", return_value=snapshot), \
         patch.object(rag_module, "build_matcher", return_value=matcher), \
         patch.object(rag_module, "retrieve", return_value=docs), \
         patch.object(rag_module, "generate_stream", side_effect=complete_stream):
        response = api_client.post(
            "/chat/stream",
            json={"session_id": _session(), "message": "Tell me about delivery"},
        )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = [
        json.loads(line[len("data: "):])
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    assert [e["type"] for e in events] == ["meta", "token", "token", "meta", "done"]
    assert events[0]["sources_found"] is False
    assert events[-2]["sources_found"] is True
    assert "".join(e["content"] for e in events if e["type"] == "token") == "Delivered fast."

    def interrupted_stream(question, context, history=None):
        yield "Partial "
        raise IncompleteGenerationError("length")

    with patch.object(rag_module, "get_live_catalog", return_value=snapshot), \
         patch.object(rag_module, "build_matcher", return_value=matcher), \
         patch.object(rag_module, "retrieve", return_value=docs), \
         patch.object(rag_module, "generate_stream", side_effect=interrupted_stream):
        response = api_client.post(
            "/chat/stream",
            json={"session_id": _session(), "message": "Tell me about delivery"},
        )
    events = [
        json.loads(line[len("data: "):])
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    assert "done" not in [e["type"] for e in events]
    assert events[-1]["type"] == "error"
    assert "".join(e["content"] for e in events if e["type"] == "token") == "Partial "


# ---------------------------------------------------------------------------
# Problem E: approved clickable WhatsApp link whenever contact info appears
# ---------------------------------------------------------------------------
def test_e_approved_whatsapp_destination_is_exact():
    assert WHATSAPP_CHAT_URL == API_BASE_URL
    assert WHATSAPP_CHAT_URL in CONTACT_INFO
    assert WHATSAPP_CHAT_URL in FRIENDLY_SERVER_ERROR


def test_e_contact_whatsapp_appends_once_and_never_touches_unrelated_answers():
    contact = "You can reach LumeLuxe at https://lumeluxe.pk or +92 331 6640555."
    result = ensure_contact_whatsapp(contact)
    assert result.startswith(contact)
    assert result.count(WHATSAPP_CHAT_URL) == 1
    assert "WhatsApp" in result
    assert ensure_contact_whatsapp(result) == result

    already = f"Contact us:\n💬 WhatsApp: {WHATSAPP_CHAT_URL}"
    assert ensure_contact_whatsapp(already) == already
    assert ensure_contact_whatsapp(already).count(WHATSAPP_CHAT_URL) == 1

    unrelated = "Hyaluronic Serum helps hydrate and smooth the skin."
    assert ensure_contact_whatsapp(unrelated) == unrelated
    assert "wa.me" not in ensure_contact_whatsapp(unrelated)


def test_e_ask_and_stream_fallbacks_include_whatsapp_once():
    matcher, snapshot = _matcher_snapshot()
    with patch.object(rag_module, "get_live_catalog", return_value=snapshot), \
         patch.object(rag_module, "build_matcher", return_value=matcher), \
         patch.object(rag_module, "retrieve", return_value=[]):
        response = service.ask(
            ChatRequest(message="Tell me about a missing policy", session_id=_session())
        )
        events = _stream_events(
            ChatRequest(message="Tell me about a missing policy", session_id=_session())
        )
    assert response.sources_found is False
    assert response.answer.count(WHATSAPP_CHAT_URL) == 1
    streamed = _tokens(events)
    assert streamed.count(WHATSAPP_CHAT_URL) == 1
    assert "WhatsApp" in streamed


def test_e_generated_contact_answer_gets_link_in_ask_and_stream_but_product_answer_does_not():
    matcher, snapshot = _matcher_snapshot()
    docs = [
        {
            "document": "LumeLuxe contact details and store information.",
            "distance": 0.2,
            "metadata": {"source": "page", "page": "about"},
        }
    ]
    contact_answer = "Contact the LumeLuxe team at https://lumeluxe.pk or call +92 331 6640555."
    product_answer = "Hyaluronic Serum is a lightweight hydrating serum for daily use."

    with patch.object(rag_module, "get_live_catalog", return_value=snapshot), \
         patch.object(rag_module, "build_matcher", return_value=matcher), \
         patch.object(rag_module, "retrieve", return_value=docs), \
         patch.object(rag_module, "generate", return_value=contact_answer):
        contact_resp = service.ask(
            ChatRequest(message="How can I contact LumeLuxe?", session_id=_session())
        )

    def contact_stream(question, context, history=None):
        yield "Contact the LumeLuxe team at https://lumeluxe.pk "
        yield "or call +92 331 6640555."

    with patch.object(rag_module, "get_live_catalog", return_value=snapshot), \
         patch.object(rag_module, "build_matcher", return_value=matcher), \
         patch.object(rag_module, "retrieve", return_value=docs), \
         patch.object(rag_module, "generate_stream", side_effect=contact_stream):
        contact_events = _stream_events(
            ChatRequest(message="How can I contact LumeLuxe?", session_id=_session())
        )
    assert contact_resp.answer.count(WHATSAPP_CHAT_URL) == 1
    assert _tokens(contact_events).count(WHATSAPP_CHAT_URL) == 1
    assert contact_events[-1] == {"type": "done"}
    # Contact answers remain sourced when evidence supports them.
    assert contact_resp.sources_found is True

    with patch.object(rag_module, "get_live_catalog", return_value=snapshot), \
         patch.object(rag_module, "build_matcher", return_value=matcher), \
         patch.object(rag_module, "retrieve", return_value=docs), \
         patch.object(rag_module, "generate", return_value=product_answer):
        product_resp = service.ask(
            ChatRequest(message="Tell me about Hyaluronic Serum", session_id=_session())
        )

    def product_stream(question, context, history=None):
        yield "Hyaluronic Serum is a lightweight hydrating "
        yield "serum for daily use."

    with patch.object(rag_module, "get_live_catalog", return_value=snapshot), \
         patch.object(rag_module, "build_matcher", return_value=matcher), \
         patch.object(rag_module, "retrieve", return_value=docs), \
         patch.object(rag_module, "generate_stream", side_effect=product_stream):
        product_events = _stream_events(
            ChatRequest(message="Tell me about Hyaluronic Serum", session_id=_session())
        )
    assert product_resp.answer == product_answer
    assert WHATSAPP_CHAT_URL not in product_resp.answer
    assert _tokens(product_events) == product_answer
    assert WHATSAPP_CHAT_URL not in _tokens(product_events)
    assert "WhatsApp" not in _tokens(product_events)


def test_e_ask_and_stream_error_fallbacks_include_whatsapp():
    session_id = _session()
    with patch.object(
        service, "_prepare", return_value=_prepared_generate(session_id)
    ), patch.object(rag_module, "generate", side_effect=RuntimeError("boom")):
        response = service.ask(ChatRequest(message="Question", session_id=session_id))
    assert response.sources_found is False
    assert response.answer.count(WHATSAPP_CHAT_URL) == 1

    def hard_failure(question, context, history=None):
        raise RuntimeError("boom")

    with patch.object(
        service, "_prepare", return_value=_prepared_generate(session_id)
    ), patch.object(rag_module, "generate_stream", side_effect=hard_failure):
        events = _stream_events(ChatRequest(message="Question", session_id=session_id))
    assert events[-1]["type"] == "error"
    assert events[-1]["content"].count(WHATSAPP_CHAT_URL) == 1
    assert "done" not in [e["type"] for e in events]
