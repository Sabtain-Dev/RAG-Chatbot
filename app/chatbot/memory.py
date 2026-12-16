import threading
import time
from collections import OrderedDict, deque
from typing import Deque, List, Optional

MAX_MESSAGES_PER_SESSION = 6
MAX_TOTAL_SESSIONS = 500
SESSION_IDLE_TTL_SECONDS = 30 * 60  # in-memory only; expired sessions are dropped

# Caps how many DISTINCT sessions are held in memory at once — without this,
# an attacker (or just a lot of real traffic) sending unlimited unique
# session_ids grows memory forever, since each new session_id was previously
# accepted with no upper bound. Chosen conservatively for a 512MB instance.
MAX_TOTAL_SESSIONS = 500


class ConversationMemory:
    """
    In-process, in-RAM conversation store keyed by session_id.
    Deliberately NOT persistent. Bounded on three axes:
    - per-session message count (deque maxlen = 6 messages)
    - total number of sessions held (LRU eviction via OrderedDict, max 500)
    - idle expiry (sessions untouched for 30 minutes are dropped)

    Clearing on reset removes the session immediately; a server restart
    clears everything. No transcripts are written to disk or logs.
    """

    def __init__(
        self,
        max_messages: int = MAX_MESSAGES_PER_SESSION,
        max_sessions: int = MAX_TOTAL_SESSIONS,
        ttl_seconds: int = SESSION_IDLE_TTL_SECONDS,
    ):
        self.max_messages = max_messages
        self.max_sessions = max_sessions
        self.ttl_seconds = ttl_seconds
        self.conversations: "OrderedDict[str, Deque[dict]]" = OrderedDict()
        self._last_seen: dict = {}
        self._lock = threading.Lock()

    def _purge_expired(self, now: Optional[float] = None) -> None:
        """Caller must hold the lock."""
        now = time.monotonic() if now is None else now
        cutoff = now - self.ttl_seconds
        expired = [sid for sid, seen in self._last_seen.items() if seen < cutoff]
        for sid in expired:
            self.conversations.pop(sid, None)
            self._last_seen.pop(sid, None)

    def _touch(self, session_id: str) -> None:
        """Marks a session as recently used and creates it if new, evicting
        the oldest session first if we're at capacity."""
        now = time.monotonic()
        if session_id in self.conversations:
            self.conversations.move_to_end(session_id)
            self._last_seen[session_id] = now
            return

        if len(self.conversations) >= self.max_sessions:
            self.conversations.popitem(last=False)  # evict least-recently-used
            # remove stale timestamp for evicted key (if any)
            live = set(self.conversations)
            for sid in list(self._last_seen):
                if sid not in live:
                    self._last_seen.pop(sid, None)

        self.conversations[session_id] = deque(maxlen=self.max_messages)
        self._last_seen[session_id] = now

    def add_message(self, session_id: str, role: str, content: str) -> None:
        with self._lock:
            self._purge_expired()
            self._touch(session_id)
            self.conversations[session_id].append({"role": role, "content": content})

    def get_history(self, session_id: str) -> List[dict]:
        with self._lock:
            self._purge_expired()
            if session_id not in self.conversations:
                return []
            self.conversations.move_to_end(session_id)
            self._last_seen[session_id] = time.monotonic()
            return list(self.conversations[session_id])

    def clear(self, session_id: str) -> None:
        with self._lock:
            self.conversations.pop(session_id, None)
            self._last_seen.pop(session_id, None)

    def active_sessions(self) -> int:
        with self._lock:
            self._purge_expired()
            return len(self.conversations)


memory = ConversationMemory()
