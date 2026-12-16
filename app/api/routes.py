import json
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from app.chatbot.rag_service import rag_service
from app.core.metrics import metrics
from app.core.rate_limit import limiter
from app.models.chat import ChatRequest, ChatResponse, SessionRequest

router = APIRouter()

@router.post("/chat", response_model=ChatResponse)
@limiter.limit("15/minute")
def chat_endpoint(request: Request, body: ChatRequest):
    """Primary chat endpoint for the web widget. Capped at 15 req/min per IP —
    generous for a real user, tight enough to stop one visitor from
    consuming the whole shared Groq quota (30 req/min total)."""
    return rag_service.ask(body)

@router.post("/chat/stream")
@limiter.limit("15/minute")
def chat_stream_endpoint(request: Request, body: ChatRequest):
    """Streams chat events as server-sent events for the web widget."""
    def event_stream():
        completed = False
        had_token = False
        interrupted = False
        try:
            for event in rag_service.stream(body):
                if event.get("type") == "token":
                    had_token = True
                elif event.get("type") == "done":
                    completed = True
                yield f"data: {json.dumps(event)}\n\n"
        except GeneratorExit:
            interrupted = True
            metrics.inc("interrupted_streams")
            raise
        except Exception as exc:
            metrics.inc("llm_failures")
            metrics.inc("errors_5xx")
            # Only the exception type is logged — never customer content.
            import logging
            logging.getLogger("lumeluxe").error("stream failed type=%s", type(exc).__name__)
            yield f"data: {json.dumps({'type': 'error', 'content': 'The assistant is temporarily unavailable. Please try again in a moment.'})}\n\n"
        finally:
            if not completed and not interrupted:
                metrics.inc("interrupted_streams")
            if completed and not had_token:
                metrics.inc("empty_streams")

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )


@router.post("/chat/reset")
@limiter.limit("10/minute")
def reset_chat(request: Request, body: SessionRequest):
    """Clears conversation memory for a session — e.g. a 'New chat' button."""
    metrics.inc("reset_requests")
    rag_service.reset_session(body.session_id)
    return {"status": "cleared", "session_id": body.session_id}