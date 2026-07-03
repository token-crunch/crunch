"""opencode agent adapter for OpenAI-compatible providers."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import cast

from crunch.agents.base import AgentAdapter, AgentConfig, quote_shell
from crunch.errors import AgentInvocationError, ConfigError
from crunch.models import EventKind, RunLimits, TokenUsage, Trajectory, TranscriptEvent

_LOG_JSON_PREFIX = re.compile(r"^\s*(?:\[[^\]]+\]\s*)?")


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


def _extract_json_line(line: str) -> dict[str, object] | None:
    stripped = line.strip()
    if not stripped:
        return None
    candidates = [stripped, _LOG_JSON_PREFIX.sub("", stripped, count=1)]
    for candidate in candidates:
        if not candidate.startswith("{"):
            continue
        try:
            loaded: object = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        return _object_dict(loaded)
    return None


def _usage_from_step_finish(part: dict[str, object]) -> TokenUsage | None:
    tokens = _object_dict(part.get("tokens"))
    if tokens is None:
        return None
    cache = _object_dict(tokens.get("cache")) or {}
    input_tokens = _as_int(tokens.get("input"))
    output_tokens = _as_int(tokens.get("output"))
    cache_read_tokens = _as_int(cache.get("read"))
    cache_write_tokens = _as_int(cache.get("write"))
    complete = all(isinstance(tokens.get(key), int) for key in ("input", "output")) and all(
        isinstance(cache.get(key), int) for key in ("read", "write")
    )
    return TokenUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read_tokens,
        cache_write_tokens=cache_write_tokens,
        complete=complete,
    )


def _parse_step_start(data: dict[str, object]) -> list[TranscriptEvent]:
    return [
        TranscriptEvent(
            seq=0,
            kind=EventKind.SYSTEM,
            content="step_start",
            tool_name=None,
            raw=data,
        )
    ]


def _parse_tool_use(data: dict[str, object]) -> list[TranscriptEvent]:
    part = _object_dict(data.get("part")) or {}
    state = _object_dict(part.get("state")) or {}
    tool_input = _object_dict(state.get("input"))
    command = _as_str(tool_input.get("command") if tool_input is not None else None)
    if not command:
        command = _as_str(state.get("title"))
    return [
        TranscriptEvent(
            seq=0,
            kind=EventKind.TOOL_CALL,
            content=command,
            tool_name=_as_str(part.get("tool")) or None,
            raw=data,
        )
    ]


def _parse_text(data: dict[str, object]) -> list[TranscriptEvent]:
    part = _object_dict(data.get("part")) or {}
    return [
        TranscriptEvent(
            seq=0,
            kind=EventKind.ASSISTANT_MESSAGE,
            content=_as_str(part.get("text")),
            tool_name=None,
            raw=data,
        )
    ]


def _parse_step_finish(
    data: dict[str, object],
) -> tuple[list[TranscriptEvent], TokenUsage | None]:
    part = _object_dict(data.get("part")) or {}
    usage = _usage_from_step_finish(part)
    if part.get("reason") == "tool-calls":
        return [], usage
    return [
        TranscriptEvent(
            seq=0,
            kind=EventKind.RESULT,
            content="step_finish",
            tool_name=None,
            raw=data,
        )
    ], usage


def _parse_opencode_event(
    data: dict[str, object],
) -> tuple[list[TranscriptEvent], TokenUsage | None]:
    event_type = data.get("type")
    if not isinstance(event_type, str):
        return [], None
    if event_type == "step_start":
        return _parse_step_start(data), None
    if event_type == "tool_use":
        return _parse_tool_use(data), None
    if event_type == "text":
        return _parse_text(data), None
    if event_type == "step_finish":
        return _parse_step_finish(data)
    return [], None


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


class OpencodeAdapter(AgentAdapter):
    kind = "opencode"

    def __init__(self, config: AgentConfig) -> None:
        super().__init__(config)
        if "cli_version" not in config.extra:
            raise ConfigError("missing required extra.cli_version for opencode adapter")
        if "provider" not in config.extra:
            raise ConfigError("missing required extra.provider for opencode adapter")

    def install_script(self) -> str:
        version = self.config.extra["cli_version"]
        return f"VERSION={version} curl -fsSL https://opencode.ai/install | bash\n"

    def build_command(self, prompt_path: str, model: str, limits: RunLimits) -> list[str]:
        del limits
        provider = self.config.extra["provider"]
        script = (
            f"opencode run --model {quote_shell(f'{provider}/{model}')} --print-logs "
            f'"$(cat {quote_shell(prompt_path)})"'
        )
        return ["bash", "-lc", script]

    def parse_transcript(self, stdout_path: Path) -> Trajectory:
        lines = _non_empty_lines(stdout_path)
        if not lines:
            raise AgentInvocationError(f"empty opencode transcript: {stdout_path}")

        parsed_events: list[TranscriptEvent] = []
        skipped = 0
        usage = TokenUsage(0, 0, 0, 0, complete=False)

        for line in lines:
            data = _extract_json_line(line)
            if data is None:
                skipped += 1
                continue

            events, event_usage = _parse_opencode_event(data)
            if event_usage is not None:
                usage = event_usage
            parsed_events.extend(events)

        if skipped / len(lines) > 0.2:
            msg = f"too many unparseable lines in opencode transcript: {stdout_path}"
            raise AgentInvocationError(msg)
        if not parsed_events:
            msg = f"no events parsed from opencode transcript: {stdout_path}"
            raise AgentInvocationError(msg)

        dense_events = _dense_events(parsed_events)
        turns = sum(1 for event in dense_events if event.kind == EventKind.ASSISTANT_MESSAGE)
        return Trajectory(
            events=dense_events,
            usage=usage,
            reported_cost_usd=None,
            turns=turns,
        )
