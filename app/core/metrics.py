"""
In-process operational metrics (D6).

Only non-content, operational signals are kept here:
- request counts/latency (path, method, status, duration)
- HTTP 5xx failures
- rate-limit (429) responses
- AI generation failures
- empty or interrupted chat streams

No message text, prompts, answers, session IDs, IP addresses, user agents,
search queries, or per-user behaviour is recorded.
"""
import threading
import time
from collections import deque
from typing import Dict

MAX_LATENCY_SAMPLES = 500
KNOWN_PATHS = {"/", "/health", "/chat", "/chat/stream", "/chat/reset", "/metrics"}


def _bucket_path(path: str) -> str:
    return path if path in KNOWN_PATHS else "other"


class Metrics:
    def __init__(self, max_samples: int = MAX_LATENCY_SAMPLES):
        self._lock = threading.Lock()
        self._started_at = time.time()
        self._latencies = deque(maxlen=max_samples)
        self._request_totals: Dict[str, int] = {}
        self._request_statuses: Dict[str, int] = {}
        self._counters: Dict[str, int] = {
            "errors_5xx": 0,
            "rate_limited_429": 0,
            "llm_failures": 0,
            "empty_streams": 0,
            "interrupted_streams": 0,
            "retrieval_empty": 0,
            "retrieval_retries": 0,
            "reset_requests": 0,
        }

    def inc(self, name: str, amount: int = 1) -> None:
        with self._lock:
            self._counters[name] = self._counters.get(name, 0) + amount

    def record_request(self, path: str, method: str, status: int, duration_ms: float) -> None:
        bucket = _bucket_path(path)
        key = f"{method.upper()} {bucket}"
        with self._lock:
            self._request_totals[key] = self._request_totals.get(key, 0) + 1
            status_key = str(status)
            self._request_statuses[status_key] = self._request_statuses.get(status_key, 0) + 1
            self._latencies.append(max(0.0, float(duration_ms)))
            if status == 429:
                self._counters["rate_limited_429"] += 1
            if status >= 500:
                self._counters["errors_5xx"] += 1

    def snapshot(self) -> dict:
        with self._lock:
            latencies = sorted(self._latencies)
            counters = dict(self._counters)
            totals = dict(self._request_totals)
            statuses = dict(self._request_statuses)
        count = len(latencies)
        if count:
            avg = sum(latencies) / count
            p95 = latencies[min(count - 1, int(round((count - 1) * 0.95)))]
            max_latency = latencies[-1]
        else:
            avg = p95 = max_latency = 0.0
        return {
            "status": "ok",
            "uptime_seconds": round(time.time() - self._started_at, 1),
            "counters": counters,
            "requests": {"total": sum(totals.values()), "by_route": totals, "by_status": statuses},
            "latency_ms": {
                "count": count,
                "avg": round(avg, 1),
                "p95": round(p95, 1),
                "max": round(max_latency, 1),
            },
        }


metrics = Metrics()
