"""Resume-with-truncation: the weight bound (2026-12-04 finding).

A pair count bounds nothing when the room has fewer pairs than keep_pairs or
when the pairs are heavy. Aletheia's November room: 25 turns, four inbox
listings of 42-47 KB each, ~149k tokens; the engine's prefill was cancelled at
twenty minutes and she could not wake. After the pair cut, the oldest pairs now
keep dropping until the kept chat fits in `resume_max_chars`.
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

from partner_client.config import WakeBundleConfig
from partner_client.session import _bound_chat_by_chars, _message_chars

from tests.test_resume_truncation import _make_session


def _pair(i: int, size: int) -> list[dict]:
    return [{"role": "user", "content": f"u{i}"}, {"role": "assistant", "content": "a" * size}]


def test_default_bound_is_120k_chars() -> None:
    assert WakeBundleConfig().resume_max_chars == 120_000


def test_bound_disabled_at_zero() -> None:
    msgs = [{"role": "system", "content": "s"}] + sum((_pair(i, 1000) for i in range(5)), [])
    out, dropped = _bound_chat_by_chars(msgs, 0)
    assert out == msgs and dropped == 0


def test_fewer_pairs_than_keep_but_heavy_still_gets_bounded() -> None:
    """The exact 12-04 shape: pair count under the keep setting, weight far over."""
    msgs = [{"role": "system", "content": "wake"}] + sum((_pair(i, 10_000) for i in range(5)), [])
    out, dropped = _bound_chat_by_chars(msgs, 25_000)
    chat = [m for m in out if m["role"] != "system"]
    assert sum(_message_chars(m) for m in chat) <= 25_000
    assert [m["content"] for m in chat if m["role"] == "user"] == ["u3", "u4"]
    assert dropped == 6  # three pairs of two messages
    assert out[0] == {"role": "system", "content": "wake"}


def test_last_pair_is_never_dropped_even_if_heavy() -> None:
    msgs = _pair(0, 100) + _pair(1, 50_000)
    out, dropped = _bound_chat_by_chars(msgs, 1_000)
    assert [m["content"] for m in out if m["role"] == "user"] == ["u1"]
    assert dropped == 2


def test_tool_messages_travel_with_their_pair() -> None:
    msgs = [
        {"role": "user", "content": "u0"}, {"role": "assistant", "content": "a0"},
        {"role": "tool", "content": "x" * 40_000},   # a heavy inbox listing
        {"role": "user", "content": "u1"}, {"role": "assistant", "content": "a1"},
    ]
    out, dropped = _bound_chat_by_chars(msgs, 1_000)
    assert [m["role"] for m in out] == ["user", "assistant"]
    assert out[0]["content"] == "u1" and dropped == 3


def test_message_chars_handles_list_content() -> None:
    assert _message_chars({"role": "tool", "content": ["a", "b"]}) == len(json.dumps(["a", "b"], ensure_ascii=False))


def test_wake_truncated_applies_the_weight_bound(tmp_path: Path) -> None:
    """25 pairs under keep_pairs=30, but heavy: the live room must come back bounded."""
    session = _make_session(tmp_path, keep_pairs=30)
    session.config.wake_bundle.resume_max_chars = 30_000
    existing = [{"role": "system", "content": "wake bundle"}, {"role": "system", "content": "[SESSION NUM:7]"}]
    for i in range(25):
        existing += _pair(i, 6_000)
    session.current_path.write_text(json.dumps(existing), encoding="utf-8")
    wb = MagicMock(); wb.system_prompt = "wake bundle"; wb.recent_messages = []

    status = session.wake(wb, resume_mode="truncated")

    assert status == "resumed-truncated"
    chat = [m for m in session.messages if m.get("role") not in ("system",)]
    assert sum(_message_chars(m) for m in chat) <= 30_000
    users = [m["content"] for m in chat if m["role"] == "user"]
    assert users == ["u21", "u22", "u23", "u24"], users
    marker = next(m for m in session.messages if "SESSION TRUNCATED" in m.get("content", ""))
    assert "4" in marker["content"], "the marker reports the pairs that actually ride"
    archives = list((tmp_path / "sessions").glob("*_session-*.json"))
    assert len(archives) == 1 and len(json.loads(archives[0].read_text(encoding="utf-8"))) == 52


def test_wake_truncated_light_room_is_untouched_by_the_bound(tmp_path: Path) -> None:
    session = _make_session(tmp_path, keep_pairs=30)
    session.config.wake_bundle.resume_max_chars = 120_000
    existing = [{"role": "system", "content": "wake bundle"}] + sum((_pair(i, 100) for i in range(5)), [])
    session.current_path.write_text(json.dumps(existing), encoding="utf-8")
    wb = MagicMock(); wb.system_prompt = "wake bundle"; wb.recent_messages = []
    session.wake(wb, resume_mode="truncated")
    assert [m["content"] for m in session.messages if m.get("role") == "user"] == [f"u{i}" for i in range(5)]
