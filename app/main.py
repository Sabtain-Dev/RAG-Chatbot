import logging
import time

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded

from app.api.routes import router
from app.core.config import ALLOWED_ORIGINS, WHATSAPP_CHAT_URL
from app.core.metrics import metrics
from app.core.rate_limit import limiter

logger = logging.getLogger("lumeluxe")

FRIENDLY_SERVER_ERROR = (
    "Something went wrong while processing your request. "
    "Please try again, or contact the LumeLuxe team for help.\n"
    f"\U0001f4ac WhatsApp: {WHATSAPP_CHAT_URL}"
)


def friendly_validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    """Simple 422 without echoing customer input or internal Pydantic details."""
    return JSONResponse(
        status_code=422,
        content={
            "detail": (
                "Invalid request. Please check your message and session, then try again."
            )
        },
    )


def friendly_rate_limit_handler(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    """Simple, actionable 429 response without internal limiter details."""
    return JSONResponse(
        status_code=429,
        content={"detail": "You are sending messages too quickly. Please wait a moment and try again."},
        headers={"Retry-After": "15"},
    )


app = FastAPI(
    title="Lumeluxe RAG Chatbot API",
    description="Backend API serving Lumeluxe E-Commerce Knowledge Base.",
    version="1.0.0",
)

# Attaches the rate limiter to the app and returns a clear 429 response when a
# visitor exceeds their per-IP limit.
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, friendly_rate_limit_handler)
app.add_exception_handler(RequestValidationError, friendly_validation_handler)


@app.middleware("http")
async def observe_requests(request: Request, call_next):
    """
    Operational metrics and safe logging only (D5/D6).

    Records route, method, status and duration. It never logs message bodies,
    prompts, answers, session IDs, IP addresses, or query strings.
    """
    start = time.perf_counter()
    path = request.url.path
    method = request.method
    try:
        response = await call_next(request)
    except Exception as exc:  # keep customer-facing errors free of internals
        duration_ms = (time.perf_counter() - start) * 1000
        metrics.record_request(path, method, 500, duration_ms)
        logger.error("Unhandled request error path=%s method=%s type=%s", path, method, type(exc).__name__)
        return JSONResponse(status_code=500, content={"detail": FRIENDLY_SERVER_ERROR})
    duration_ms = (time.perf_counter() - start) * 1000
    metrics.record_request(path, method, response.status_code, duration_ms)
    # Never cache customer conversation responses in browsers/proxies.
    response.headers.setdefault("Cache-Control", "no-store")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    if path not in ("/health", "/metrics"):
        logger.info(
            "request path=%s method=%s status=%s duration_ms=%.1f",
            path,
            method,
            response.status_code,
            duration_ms,
        )
    return response


# CORS added after the metrics middleware so it is outermost and applies to all
# responses (including safe 500 responses). Exact allowlist only (A1/D3).
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(ALLOWED_ORIGINS),
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["Accept", "Content-Type"],
    max_age=600,
)

app.include_router(router)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Fallback friendly error handler; logs only the exception type."""
    logger.error("Unhandled error path=%s type=%s", request.url.path, type(exc).__name__)
    return JSONResponse(status_code=500, content={"detail": FRIENDLY_SERVER_ERROR})


@app.get("/")
def root():
    return {"message": "Lumeluxe Chatbot Backend Running"}


@app.get("/health")
def health():
    return {"status": "healthy"}


@app.get("/metrics")
def operational_metrics():
    """Non-content operational health/error/latency metrics (D6)."""
    return JSONResponse(content=metrics.snapshot(), headers={"Cache-Control": "no-store"})
