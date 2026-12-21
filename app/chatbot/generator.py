import time
import threading
from collections import deque
from typing import Generator, List, Optional, Dict
from groq import Groq
from app.chatbot.prompts import SYSTEM_PROMPT
from app.core.config import GROQ_API_KEY, GROQ_MODEL, GROQ_MAX_TOKENS

client = Groq(api_key=GROQ_API_KEY)


class GenerationError(Exception):
    """The model returned no usable completion."""


class IncompleteGenerationError(GenerationError):
    """The model stopped before producing a complete answer."""

    def __init__(self, message: str = "incomplete response", partial: str = ""):
        super().__init__(message)
        self.partial = partial or ""


class GroqRateLimiter:
    """
    Throttles OUTGOING calls to Groq to stay under its 30 requests/minute
    limit — this is what actually prevents "1000 users at once" from
    breaking the chatbot: instead of all requests hitting Groq
    simultaneously and getting rejected, they queue briefly and go out at
    a safe, steady rate. Set to 25/min, leaving headroom under Groq's cap.
    """

    def __init__(self, max_calls: int = 25, period_seconds: float = 60.0):
        self.max_calls = max_calls
        self.period = period_seconds
        self.call_times: deque = deque()
        self._lock = threading.Lock()

    def wait_for_slot(self) -> None:
        with self._lock:
            now = time.monotonic()
            while self.call_times and now - self.call_times[0] > self.period:
                self.call_times.popleft()

            if len(self.call_times) >= self.max_calls:
                sleep_time = self.period - (now - self.call_times[0])
                if sleep_time > 0:
                    time.sleep(sleep_time)
                now = time.monotonic()
                while self.call_times and now - self.call_times[0] > self.period:
                    self.call_times.popleft()

            self.call_times.append(time.monotonic())


_rate_limiter = GroqRateLimiter()


def _build_messages(question: str, context: str, history: Optional[List[Dict]] = None) -> list:
    """Same structure as before — [system] + prior turns + current turn with
    retrieved Context. Swapping the LLM provider doesn't change this logic
    at all, only how the messages get sent below."""
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    for turn in history or []:
        messages.append({"role": turn["role"], "content": turn["content"]})
    messages.append({"role": "user", "content": f"Context:\n{context}\n\nQuestion:\n{question}"})
    return messages


def generate(question: str, context: str, history: Optional[List[Dict]] = None) -> str:
    """Non-streaming generation returning complete text string."""
    messages = _build_messages(question, context, history)

    _rate_limiter.wait_for_slot()
    response = client.chat.completions.create(
        model=GROQ_MODEL,
        messages=messages,
        temperature=0.0,
        max_tokens=GROQ_MAX_TOKENS,
    )
    choices = getattr(response, "choices", None) or []
    if not choices:
        raise GenerationError("model returned no choices")
    choice = choices[0]
    content = getattr(getattr(choice, "message", None), "content", None)
    finish_reason = getattr(choice, "finish_reason", None)
    if finish_reason != "stop":
        raise IncompleteGenerationError(
            f"model stopped with finish_reason={finish_reason}",
            partial=str(content or ""),
        )
    if not content or not str(content).strip():
        raise GenerationError("model returned an empty answer")
    return str(content)


def generate_stream(question: str, context: str, history: Optional[List[Dict]] = None) -> Generator[str, None, None]:
    """Streaming generator yielding tokens in real-time.

    Empty/usage chunks are ignored. A stream is only treated as complete when
    the provider explicitly reports ``finish_reason == "stop"``; a truncated
    or abruptly-ended stream raises IncompleteGenerationError after yielding
    the valid partial tokens so callers never mark it complete.
    """
    messages = _build_messages(question, context, history)

    _rate_limiter.wait_for_slot()
    stream = client.chat.completions.create(
        model=GROQ_MODEL,
        messages=messages,
        temperature=0.0,
        max_tokens=GROQ_MAX_TOKENS,
        stream=True,
    )

    finish_reason = None
    for chunk in stream:
        choices = getattr(chunk, "choices", None) or []
        if not choices:
            continue
        choice = choices[0]
        reason = getattr(choice, "finish_reason", None)
        if reason:
            finish_reason = reason
        delta = getattr(getattr(choice, "delta", None), "content", None)
        if delta:
            yield delta

    if finish_reason is None:
        raise IncompleteGenerationError("stream ended without a finish_reason")
    if finish_reason != "stop":
        raise IncompleteGenerationError(f"stream stopped with finish_reason={finish_reason}")