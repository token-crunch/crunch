"""Tests for transcript read/write helpers."""

from __future__ import annotations

from pathlib import Path

import pytest

from crunch.errors import CrunchError
from crunch.models import EventKind, TranscriptEvent
from crunch.redact import REDACTED, Redactor
from crunch.trajectory import count_turns, read_transcript, write_transcript


def test_roundtrip(tmp_path: Path) -> None:
    passthrough_value = "s3cr3t-value"
    anthropic_key = "sk-ant-" + "Z" * 24
    events = (
        TranscriptEvent(
            seq=9,
            kind=EventKind.SYSTEM,
            content=f"boot {anthropic_key}",
            tool_name=None,
            raw={"note": passthrough_value},
        ),
        TranscriptEvent(
            seq=10,
            kind=EventKind.ASSISTANT_MESSAGE,
            content="working",
            tool_name=None,
            raw={},
        ),
        TranscriptEvent(
            seq=11,
            kind=EventKind.TOOL_CALL,
            content="grep secrets",
            tool_name="bash",
            raw={"args": {"cmd": passthrough_value}},
        ),
    )
    path = tmp_path / "transcript.jsonl"
    write_transcript(events, path, Redactor([passthrough_value]))

    loaded = read_transcript(path)
    assert len(loaded) == 3
    assert [event.seq for event in loaded] == [1, 2, 3]
    assert loaded[0].kind == EventKind.SYSTEM
    assert loaded[1].kind == EventKind.ASSISTANT_MESSAGE
    assert loaded[2].kind == EventKind.TOOL_CALL
    assert anthropic_key not in loaded[0].content
    assert passthrough_value not in str(loaded[0].raw)
    assert loaded[0].content.endswith(REDACTED)
    assert count_turns(loaded) == 1


def test_corrupt_line_raises(tmp_path: Path) -> None:
    path = tmp_path / "transcript.jsonl"
    path.write_text(
        '{"seq": 1, "kind": "system", "content": "ok", "tool_name": null, "raw": {}}\n{broken\n',
        encoding="utf-8",
    )
    with pytest.raises(CrunchError, match="line 2"):
        read_transcript(path)
