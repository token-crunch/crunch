"""Normalized transcript read/write helpers."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast

from crunch.errors import CrunchError
from crunch.models import EventKind, TranscriptEvent
from crunch.redact import Redactor


def _redact_raw(value: object, redactor: Redactor) -> object:
    if isinstance(value, str):
        return redactor.redact(value)
    if isinstance(value, dict):
        value_dict = cast(dict[object, object], value)
        redacted: dict[str, object] = {}
        for key_obj, item in value_dict.items():
            redacted[str(key_obj)] = _redact_raw(item, redactor)
        return redacted
    if isinstance(value, list):
        value_list = cast(list[object], value)
        return [_redact_raw(item, redactor) for item in value_list]
    return value


def _event_to_record(event: TranscriptEvent, seq: int, redactor: Redactor) -> dict[str, object]:
    return {
        "seq": seq,
        "kind": event.kind.value,
        "content": redactor.redact(event.content),
        "tool_name": (None if event.tool_name is None else redactor.redact(event.tool_name)),
        "raw": _redact_raw(dict(event.raw), redactor),
    }


def _parse_event(data: Mapping[str, object]) -> TranscriptEvent:
    seq = data.get("seq")
    kind = data.get("kind")
    content = data.get("content")
    tool_name = data.get("tool_name")
    raw = data.get("raw")

    if not isinstance(seq, int):
        raise CrunchError("transcript event seq must be an integer")
    if not isinstance(kind, str):
        raise CrunchError("transcript event kind must be a string")
    if not isinstance(content, str):
        raise CrunchError("transcript event content must be a string")
    if tool_name is not None and not isinstance(tool_name, str):
        raise CrunchError("transcript event tool_name must be a string or null")
    if not isinstance(raw, dict):
        raise CrunchError("transcript event raw must be an object")
    raw_dict = cast(dict[object, object], raw)
    raw_map: dict[str, object] = {}
    for key_obj, item in raw_dict.items():
        if not isinstance(key_obj, str):
            raise CrunchError("transcript event raw keys must be strings")
        raw_map[key_obj] = item

    return TranscriptEvent(
        seq=seq,
        kind=EventKind(kind),
        content=content,
        tool_name=tool_name,
        raw=raw_map,
    )


def write_transcript(
    events: Sequence[TranscriptEvent],
    path: Path,
    redactor: Redactor,
) -> None:
    """Write redacted transcript events as dense 1-based JSONL."""
    lines: list[str] = []
    for index, event in enumerate(events, start=1):
        record = _event_to_record(event, index, redactor)
        lines.append(json.dumps(record, ensure_ascii=False))
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def read_transcript(path: Path) -> tuple[TranscriptEvent, ...]:
    """Read transcript events from JSONL, raising on corrupt lines."""
    text = path.read_text(encoding="utf-8")
    events: list[TranscriptEvent] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            loaded_obj: object = json.loads(line)
        except json.JSONDecodeError as exc:
            raise CrunchError(f"invalid transcript JSON on line {line_number}: {exc.msg}") from exc
        if not isinstance(loaded_obj, dict):
            raise CrunchError(f"invalid transcript event on line {line_number}: expected object")
        loaded_dict = cast(dict[object, object], loaded_obj)
        record: dict[str, object] = {}
        for key_obj, item in loaded_dict.items():
            if not isinstance(key_obj, str):
                raise CrunchError(
                    f"invalid transcript event on line {line_number}: keys must be strings"
                )
            record[key_obj] = item
        try:
            events.append(_parse_event(record))
        except (CrunchError, ValueError) as exc:
            raise CrunchError(f"invalid transcript event on line {line_number}: {exc}") from exc
    return tuple(events)


def count_turns(events: Sequence[TranscriptEvent]) -> int:
    """Count assistant messages in a transcript."""
    return sum(1 for event in events if event.kind == EventKind.ASSISTANT_MESSAGE)
