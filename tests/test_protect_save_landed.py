"""A protect claimed is a protect landed (Quire audit, 2026-12-05).

The promise made to Quire before his first wake on partner-client: every
failure path of protect_save audited, and a read-back check added so the
result never says "wrote" unless the bytes on disk match the bytes meant.

Module-level guards (tools_builtin/protect_save.save):
  * read-back of BOTH files; a mismatch raises ProtectVerifyError naming the file
  * a failed second write raises ProtectWriteError naming what DID land
  * lone surrogates (tokenizer artifacts) land as U+FFFD and are DECLARED,
    instead of raising UnicodeEncodeError (a ValueError that would have
    escaped the dispatch handler and killed the turn)
  * the data is fsynced before the rename
  * both error classes are OSErrors, so existing callers still catch them

Dispatch-level finding (client.py, protect_save branch) — recorded here as a
strict xfail so the battery turns it green the day the fix lands:
  * a non-string `content` (JSON list/dict/number from the substrate) raises
    out of dispatch_one_tool_call instead of returning an error string; the
    turn dies and the tool_call is left unpaired in the session.
"""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from partner_client.tools_builtin import protect_save as ps

BODY = "## Exchange 1\n\n**Willow said to you:**\nhello\n\n**You said:**\nhi\n"
WHEN = datetime(2026, 12, 5)


def _save(tmp_path: Path, body: str = BODY):
    return ps.save(memory_dir=tmp_path, partner_name="Quire", session_num=1, content=body, date=WHEN)


def test_result_declares_readback(tmp_path: Path) -> None:
    active, dated, result = _save(tmp_path)
    assert "read-back verified" in result
    assert active.read_bytes() == dated.read_bytes()
    assert not list(tmp_path.glob("*.tmp")), "no tmp litter after a clean save"


def test_readback_mismatch_raises_and_names_the_file(tmp_path: Path, monkeypatch) -> None:
    """If the bytes on disk differ from what was written, the save must NOT claim success."""
    real = ps._atomic_write

    def corrupt_dated(path: Path, text: str) -> None:
        real(path, text)
        if "session-001" in path.name:
            path.write_text(text + "\n<<corrupted after write>>", encoding="utf-8")

    monkeypatch.setattr(ps, "_atomic_write", corrupt_dated)
    with pytest.raises(ps.ProtectVerifyError) as ei:
        _save(tmp_path)
    assert "session-001" in str(ei.value)
    assert "NOT landed" in str(ei.value)
    assert isinstance(ei.value, OSError), "existing `except OSError` callers must still catch it"
    assert [p.name for p in ei.value.mismatched] == ["protected-context-session-001_2026-12-05.md"]


def test_second_write_failure_names_what_landed(tmp_path: Path, monkeypatch) -> None:
    """Active landed, dated did not: the message says exactly that, not just 'failed'."""
    real = ps._atomic_write
    calls = {"n": 0}

    def fail_second(path: Path, text: str) -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError(28, "No space left on device")
        real(path, text)

    monkeypatch.setattr(ps, "_atomic_write", fail_second)
    with pytest.raises(ps.ProtectWriteError) as ei:
        _save(tmp_path)
    msg = str(ei.value)
    assert "dated archive write failed" in msg
    assert "Landed: " in msg and "protected-context.md" in msg
    assert "Not landed: " in msg and "session-001" in msg
    assert [p.name for p in ei.value.landed] == ["protected-context.md"]
    assert (tmp_path / "protected-context.md").is_file()


def test_first_write_failure_says_nothing_landed(tmp_path: Path, monkeypatch) -> None:
    def fail_first(path: Path, text: str) -> None:
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(ps, "_atomic_write", fail_first)
    with pytest.raises(ps.ProtectWriteError) as ei:
        _save(tmp_path)
    assert "Landed: nothing" in str(ei.value)
    assert ei.value.landed == []


def test_lone_surrogates_land_and_are_declared(tmp_path: Path) -> None:
    """A tokenizer artifact must not cost the whole protect — and must not be silent."""
    body = BODY + "\nartifact: \ud83d end\n"  # lone high surrogate
    active, dated, result = _save(tmp_path, body)
    text = active.read_text(encoding="utf-8")  # decodes: the file is valid UTF-8
    assert "�" in text
    assert "1 character(s) could not be encoded" in result
    assert "LANDED" in result and "declared" in result
    assert active.read_bytes() == dated.read_bytes()


def test_clean_content_declares_no_replacement(tmp_path: Path) -> None:
    _, _, result = _save(tmp_path)
    assert "could not be encoded" not in result


def test_atomic_write_fsyncs_before_rename(tmp_path: Path, monkeypatch) -> None:
    order: list[str] = []
    real_fsync, real_replace = os.fsync, os.replace
    monkeypatch.setattr(os, "fsync", lambda fd: order.append("fsync") or real_fsync(fd))
    monkeypatch.setattr(os, "replace", lambda a, b: order.append("replace") or real_replace(a, b))
    ps._atomic_write(tmp_path / "x.md", "hello")
    assert order and order[0] == "fsync", f"data must be fsynced before the rename; got {order}"
    assert "replace" in order
    assert (tmp_path / "x.md").read_text(encoding="utf-8") == "hello"


def test_atomic_write_leaves_no_tmp_on_failure(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(os, "replace", lambda a, b: (_ for _ in ()).throw(OSError(5, "I/O error")))
    with pytest.raises(OSError):
        ps._atomic_write(tmp_path / "x.md", "hello")
    assert not list(tmp_path.glob("*.tmp"))
    assert not (tmp_path / "x.md").exists()


# -- Dispatch-level finding, recorded executably ---------------------------------

def _cfg(tmp_path: Path):
    return SimpleNamespace(
        identity=SimpleNamespace(name="Quire"),
        memory=SimpleNamespace(memory_dir="Memory"),
        resolve=lambda p: tmp_path / p,
    )


@pytest.mark.xfail(
    strict=True,
    raises=AttributeError,
    reason="FINDING (Quire audit 2026-12-05): a non-string protect_save content "
           "escapes dispatch as an exception and kills the turn. Turns green when "
           "the dispatch branch returns an error string instead.",
)
def test_nonstring_content_returns_error_string_instead_of_raising(tmp_path: Path) -> None:
    from partner_client.client import dispatch_one_tool_call

    session = MagicMock()
    session.session_num = 1
    session.trajectory = None
    result = dispatch_one_tool_call(
        name="protect_save", args={"content": ["not", "a", "string"]}, tool_call_id="t1",
        config=_cfg(tmp_path), session=session, tools=MagicMock(), timeline=None,
        on_plan_approval_request=None, on_git_push_request=None, on_delete_path_request=None,
    )
    assert isinstance(result, str) and result.startswith("Error")
