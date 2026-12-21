# tests/test_api.py
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.chatbot.product_catalog import CatalogSnapshot, ProductMatcher
from app.core.rate_limit import limiter
from app.main import FRIENDLY_SERVER_ERROR, app

client = TestClient(app)


@pytest.fixture(autouse=True)
def _reset_rate_limits():
    limiter.reset()
    yield
    limiter.reset()


def test_health():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "healthy"


def test_root():
    response = client.get("/")
    assert response.status_code == 200


# Mocks both retrieval and generation so this test is deterministic and
# safe in CI — it validates the API contract (schema, status codes,
# session_id round-trip), not RAG quality.
@patch("app.chatbot.rag_service.build_matcher", return_value=ProductMatcher([]))
@patch(
    "app.chatbot.rag_service.get_live_catalog",
    return_value=CatalogSnapshot(available=True, products=(), checked_at=0.0),
)
@patch("app.chatbot.rag_service.generate")
@patch("app.chatbot.rag_service.retrieve")
def test_chat_returns_valid_schema(
    mock_retrieve, mock_generate, mock_catalog, mock_matcher
):
    mock_retrieve.return_value = [
        {
            "document": "LumeLuxe delivers across Pakistan within 3-5 working days.",
            "distance": 0.2,
            "metadata": {
                "source": "page",
                "page": "homepage",
            },
        }
    ]
    mock_generate.return_value = "LumeLuxe delivers across Pakistan within 3-5 working days."

    response = client.post(
        "/chat",
        json={"session_id": "test-session", "message": "Tell me about LumeLuxe delivery"},
    )

    assert response.status_code == 200
    data = response.json()
    assert "answer" in data
    assert data["session_id"] == "test-session"
    assert data["sources_found"] is True
    assert response.headers.get("cache-control") == "no-store"
    mock_catalog.assert_called_once()
    mock_matcher.assert_called_once()


def test_chat_fallback_when_no_results():
    with patch("app.chatbot.rag_service.retrieve", return_value=[]):
        response = client.post(
            "/chat",
            json={"session_id": "test-session-2", "message": "Do you ship internationally?"},
        )
        data = response.json()
        assert data["sources_found"] is False
        assert "couldn't find" in data["answer"].lower()


# ---- CORS (A1/D3): exact allowlist only --------------------------------


@pytest.mark.parametrize("origin", ["https://lumeluxe.vercel.app", "http://localhost:5173"])
def test_cors_allows_only_approved_origins(origin):
    response = client.options(
        "/chat",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin
    assert response.headers.get("access-control-allow-credentials") is None


@pytest.mark.parametrize(
    "origin",
    [
        "https://lumeluxe-chatbot-git-main-abc123.vercel.app",
        "https://lumeluxe-chatbot.vercel.app",
        "https://lumeluxe.pk",
        "https://www.lumeluxe.pk",
        "http://127.0.0.1:5500",
        "http://localhost:5500",
        "https://evil.example",
        "null",
    ],
)
def test_cors_rejects_unapproved_origins(origin):
    response = client.options(
        "/chat",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers


def test_cors_restricts_methods_and_headers():
    response = client.options(
        "/chat",
        headers={
            "Origin": "https://lumeluxe.vercel.app",
            "Access-Control-Request-Method": "DELETE",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert response.status_code == 400

    response = client.options(
        "/chat",
        headers={
            "Origin": "https://lumeluxe.vercel.app",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "x-custom-header",
        },
    )
    assert response.status_code == 400


# ---- Validation (D3/D5) -------------------------------------------------


def test_chat_rejects_empty_message():
    response = client.post("/chat", json={"session_id": "x", "message": ""})
    assert response.status_code == 422
    assert "detail" in response.json()


@pytest.mark.parametrize(
    "payload",
    [
        {"session_id": "x", "message": "   "},
        {"session_id": "x", "message": "a" * 1001},
        {"session_id": "bad session!", "message": "hello"},
        {"session_id": "s" * 65, "message": "hello"},
        {"session_id": "x", "message": "hello", "unexpected": "field"},
        {"session_id": "x", "message": "hello\x00world"},
    ],
)
def test_chat_validation_is_strict_and_friendly(payload):
    response = client.post("/chat", json=payload)
    assert response.status_code == 422
    body = response.text
    assert "unexpected" not in body
    # Validation responses must not echo customer input or internals.
    if payload.get("message"):
        assert payload["message"][:10] not in body


def test_reset_validates_session_id():
    response = client.post("/chat/reset", json={"session_id": "bad id!"})
    assert response.status_code == 422
    response = client.post("/chat/reset", json={})
    assert response.status_code == 422


def test_reset_clears_memory_and_returns_status():
    from app.chatbot.memory import memory

    memory.add_message("reset-me", "user", "hello")
    response = client.post("/chat/reset", json={"session_id": "reset-me"})
    assert response.status_code == 200
    assert response.json() == {"status": "cleared", "session_id": "reset-me"}
    assert memory.get_history("reset-me") == []


# ---- Safe errors and operational metrics (D5/D6) ------------------------


def test_unhandled_error_does_not_leak_internals():
    with patch("app.chatbot.rag_service.rag_service.ask", side_effect=RuntimeError("secret-db-uri")):
        response = client.post(
            "/chat", json={"session_id": "err-session", "message": "hello there"}
        )
    assert response.status_code == 500
    assert response.json()["detail"] == FRIENDLY_SERVER_ERROR
    assert "secret-db-uri" not in response.text
    assert "Traceback" not in response.text


def test_metrics_have_no_message_content():
    secret_message = "my private question about order 12345"
    with patch("app.chatbot.rag_service.rag_service.ask") as mock_ask:
        from app.models.chat import ChatResponse

        mock_ask.return_value = ChatResponse(
            answer="hi", sources_found=False, session_id="metrics-session"
        )
        client.post("/chat", json={"session_id": "metrics-session", "message": secret_message})
    response = client.get("/metrics")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    text = response.text
    assert secret_message not in text
    assert "metrics-session" not in text
    for key in ("rate_limited_429", "llm_failures", "empty_streams", "interrupted_streams"):
        assert key in data["counters"]


def test_rate_limit_preserved_and_friendly():
    from app.models.chat import ChatResponse

    with patch("app.chatbot.rag_service.rag_service.ask") as mock_ask:
        mock_ask.return_value = ChatResponse(answer="ok", sources_found=False, session_id="rl")
        for _ in range(15):
            response = client.post("/chat", json={"session_id": "rl", "message": "hello"})
            assert response.status_code == 200
        limited = client.post("/chat", json={"session_id": "rl", "message": "hello"})
    assert limited.status_code == 429
    assert "too quickly" in limited.json()["detail"].lower()
    assert limited.headers.get("retry-after") == "15"
