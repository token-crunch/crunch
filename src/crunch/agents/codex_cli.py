"""Codex CLI agent adapter."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

from crunch.agents.base import AgentAdapter, AgentConfig, quote_shell
from crunch.errors import AgentInvocationError, ConfigError
from crunch.models import EventKind, RunLimits, TokenUsage, Trajectory, TranscriptEvent

_NODE_BOOTSTRAP = """\
if ! command -v npm >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq nodejs npm
fi
"""


def _object_dict(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    value_dict = cast(dict[object, object], value)
    normalized: dict[str, object] = {}
    for key_obj, item in value_dict.items():
        if not isinstance(key_obj, str):
            return None
        normalized[key_obj] = item
    return normalized


def _as_int(value: object, default: int = 0) -> int:
    return value if isinstance(value, int) else default


def _as_str(value: object, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _non_empty_lines(stdout_path: Path) -> list[str]:
    return [line for line in stdout_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _usage_from_codex(data: dict[str, object]) -> TokenUsage:
    usage_data = _object_dict(data.get("usage"))
    if usage_data is None:
        payload = _object_dict(data.get("payload"))
        if payload is not None and payload.get("type") == "token_count":
            info = _object_dict(payload.get("info"))
            if info is not None:
                usage_data = _object_dict(info.get("total_token_usage"))
    if usage_data is None:
        return TokenUsage(0, 0, 0, 0, complete=False)

    input_tokens = _as_int(usage_data.get("input_tokens"))
    output_tokens = _as_int(usage_data.get("output_tokens"))
    cache_read_tokens = _as_int(usage_data.get("cached_input_tokens"))
    cache_write_tokens = _as_int(usage_data.get("cache_write_tokens"))
    complete = all(
        key in usage_data and isinstance(usage_data[key], int)
        for key in (
            "input_tokens",
            "output_tokens",
            "cached_input_tokens",
            "cache_write_tokens",
        )
    )
    return TokenUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read_tokens,
        cache_write_tokens=cache_write_tokens,
        complete=complete,
    )


def _item_type(item: dict[str, object]) -> str | None:
    item_type = item.get("type")
    if isinstance(item_type, str):
        return item_type
    legacy_type = item.get("item_type")
    return legacy_type if isinstance(legacy_type, str) else None


def _parse_thread_started(data: dict[str, object]) -> list[TranscriptEvent]:
    return [
        TranscriptEvent(
            seq=0,
            kind=EventKind.SYSTEM,
            content="thread.started",
            tool_name=None,
            raw=data,
        )
    ]


def _parse_item_started(data: dict[str, object]) -> list[TranscriptEvent]:
    item = _object_dict(data.get("item"))
    if item is None or _item_type(item) != "command_execution":
        return []
    return [
        TranscriptEvent(
            seq=0,
            kind=EventKind.TOOL_CALL,
            content=_as_str(item.get("command")),
            tool_name="command_execution",
            raw=data,
        )
    ]


def _parse_item_completed(data: dict[str, object]) -> list[TranscriptEvent]:
    item = _object_dict(data.get("item"))
    if item is None:
        return []
    item_type = _item_type(item)
    if item_type == "command_execution":
        return [
            TranscriptEvent(
                seq=0,
                kind=EventKind.TOOL_RESULT,
                content=_as_str(item.get("output")),
                tool_name="command_execution",
                raw=data,
            )
        ]
    if item_type in {"agent_message", "assistant_message"}:
        return [
            TranscriptEvent(
                seq=0,
                kind=EventKind.ASSISTANT_MESSAGE,
                content=_as_str(item.get("text")),
                tool_name=None,
                raw=data,
            )
        ]
    return []


def _parse_turn_completed(data: dict[str, object]) -> list[TranscriptEvent]:
    return [
        TranscriptEvent(
            seq=0,
            kind=EventKind.RESULT,
            content="turn.completed",
            tool_name=None,
            raw=data,
        )
    ]


def _parse_codex_event(data: dict[str, object]) -> list[TranscriptEvent]:
    event_type = data.get("type")
    if not isinstance(event_type, str):
        return []
    if event_type == "thread.started":
        return _parse_thread_started(data)
    if event_type == "item.started":
        return _parse_item_started(data)
    if event_type == "item.completed":
        return _parse_item_completed(data)
    if event_type == "turn.completed":
        return _parse_turn_completed(data)
    return []


def _dense_events(parsed_events: list[TranscriptEvent]) -> tuple[TranscriptEvent, ...]:
    return tuple(
        TranscriptEvent(
            seq=index,
            kind=event.kind,
            content=event.content,
            tool_name=event.tool_name,
            raw=event.raw,
        )
        for index, event in enumerate(parsed_events, start=1)
    )


class CodexCliAdapter(AgentAdapter):
    kind = "codex_cli"

    def __init__(self, config: AgentConfig) -> None:
        super().__init__(config)
        if "cli_version" not in config.extra:
            raise ConfigError("missing required extra.cli_version for codex_cli adapter")

    def install_script(self) -> str:
        version = self.config.extra["cli_version"]
        return f"{_NODE_BOOTSTRAP}npm install -g @openai/codex@{version}\n"

    def build_command(self, prompt_path: str, model: str, limits: RunLimits) -> list[str]:
        del limits
        script = (
            f"codex exec --model {quote_shell(model)} --json --skip-git-repo-check "
            f'--sandbox danger-full-access "$(cat {quote_shell(prompt_path)})"'
        )
        return ["bash", "-lc", script]

    def parse_transcript(self, stdout_path: Path) -> Trajectory:
        lines = _non_empty_lines(stdout_path)
        if not lines:
            raise AgentInvocationError(f"empty codex_cli transcript: {stdout_path}")

        parsed_events: list[TranscriptEvent] = []
        skipped = 0
        usage = TokenUsage(0, 0, 0, 0, complete=False)

        for line in lines:
            try:
                loaded: object = json.loads(line)
            except json.JSONDecodeError:
                skipped += 1
                continue
            data = _object_dict(loaded)
            if data is None:
                skipped += 1
                continue

            event_usage = _usage_from_codex(data)
            if event_usage.complete or (
                event_usage.input_tokens
                or event_usage.output_tokens
                or event_usage.cache_read_tokens
                or event_usage.cache_write_tokens
            ):
                usage = event_usage

            parsed_events.extend(_parse_codex_event(data))

        if skipped / len(lines) > 0.2:
            msg = f"too many unparseable lines in codex_cli transcript: {stdout_path}"
            raise AgentInvocationError(msg)
        if not parsed_events:
            msg = f"no events parsed from codex_cli transcript: {stdout_path}"
            raise AgentInvocationError(msg)

        dense_events = _dense_events(parsed_events)
        turns = sum(1 for event in dense_events if event.kind == EventKind.ASSISTANT_MESSAGE)
        return Trajectory(
            events=dense_events,
            usage=usage,
            reported_cost_usd=None,
            turns=turns,
        )
