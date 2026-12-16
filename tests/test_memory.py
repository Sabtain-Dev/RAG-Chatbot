"""Retention and bounded-memory tests (D2).

The conversation store is intentionally in-RAM only. These tests pin the
three bounds (messages per session, total sessions, idle TTL) and reset
isolation so changes cannot silently make it unbounded or persistent.
"""
from unittest.mock import patch

from app.chatbot.memory import ConversationMemory


def test_session_history_is_capped_to_last_six_messages():
    mem = ConversationMemory(max_messages=6, max_sessions=10, ttl_seconds=60)
    for n in range(8):
        mem.add_message("s", "user", f"u{n}")
        mem.add_message("s", "assistant", f"a{n}")
    history = mem.get_history("s")
    assert len(history) == 6
    assert [m["content"] for m in history] == ["u5", "a5", "u6", "a6", "u7", "a7"]


def test_idle_sessions_expire_after_ttl():
    mem = ConversationMemory(max_messages=6, max_sessions=10, ttl_seconds=60)
    with patch("app.chatbot.memory.time.monotonic", return_value=100.0):
        mem.add_message("idle", "user", "hello")
    with patch("app.chatbot.memory.time.monotonic", return_value=161.0):
        assert mem.get_history("idle") == []
        assert mem.active_sessions() == 0


def test_total_sessions_evict_least_recently_used():
    mem = ConversationMemory(max_messages=6, max_sessions=2, ttl_seconds=600)
    with patch("app.chatbot.memory.time.monotonic", return_value=100.0):
        mem.add_message("first", "user", "one")
        mem.add_message("second", "user", "two")
        # Refresh first so second becomes the least-recently-used session.
        assert len(mem.get_history("first")) == 1
        mem.add_message("third", "user", "three")
        assert mem.get_history("first")
        assert mem.get_history("second") == []
        assert mem.get_history("third")


def test_reset_clears_only_target_session():
    mem = ConversationMemory(max_messages=6, max_sessions=10, ttl_seconds=60)
    mem.add_message("a", "user", "alpha")
    mem.add_message("b", "user", "beta")
    mem.clear("a")
    assert mem.get_history("a") == []
    assert mem.get_history("b") == [{"role": "user", "content": "beta"}]
