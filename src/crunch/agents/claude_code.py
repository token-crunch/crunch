"""Claude Code CLI agent adapter."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

from crunch.agents.base import AgentAdapter, AgentConfig, quote_shell
from crunch.errors import AgentInvocationError, ConfigError
from crunch.models import (
    ContextStrategy,
    EventKind,
    RunLimits,
    TokenUsage,
    Trajectory,
    TranscriptEvent,
)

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


def _content_blocks(message: dict[str, object]) -> list[dict[str, object]]:
    raw_content = message.get("content")
    if not isinstance(raw_content, list):
        return []
    content_list = cast(list[object], raw_content)
    blocks: list[dict[str, object]] = []
    for item in content_list:
        block = _object_dict(item)
        if block is not None:
            blocks.append(block)
    return blocks


def _text_from_blocks(blocks: list[dict[str, object]]) -> str:
    parts: list[str] = []
    for block in blocks:
        if block.get("type") == "text":
            parts.append(_as_str(block.get("text")))
    return "\n".join(parts)


def _tool_result_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    content_list = cast(list[object], content)
    text_parts: list[str] = []
    for item in content_list:
        item_dict = _object_dict(item)
        if item_dict is not None:
            text_parts.append(_as_str(item_dict.get("text")))
    return "\n".join(text_parts)


def _usage_from_result(data: dict[str, object]) -> TokenUsage:
    usage_data = _object_dict(data.get("usage")) or {}
    input_tokens = _as_int(usage_data.get("input_tokens"))
    output_tokens = _as_int(usage_data.get("output_tokens"))
    cache_read_tokens = _as_int(usage_data.get("cache_read_tokens"))
    cache_write_tokens = _as_int(usage_data.get("cache_write_tokens"))
    complete = all(
        key in usage_data and isinstance(usage_data[key], int)
        for key in (
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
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


def _parse_system_event(data: dict[str, object]) -> list[TranscriptEvent]:
    subtype = data.get("subtype")
    content = f"system:{subtype}" if isinstance(subtype, str) else "system"
    return [
        TranscriptEvent(
            seq=0,
            kind=EventKind.SYSTEM,
            content=content,
            tool_name=None,
            raw=data,
        )
    ]


def _parse_assistant_event(data: dict[str, object]) -> list[TranscriptEvent]:
    message = _object_dict(data.get("message"))
    if message is None:
        return []
    blocks = _content_blocks(message)
    events: list[TranscriptEvent] = []
    text = _text_from_blocks(blocks)
    if text or not any(block.get("type") == "tool_use" for block in blocks):
        events.append(
            TranscriptEvent(
                seq=0,
                kind=EventKind.ASSISTANT_MESSAGE,
                content=text,
                tool_name=None,
                raw=data,
            )
        )
    for block in blocks:
        if block.get("type") != "tool_use":
            continue
        tool_input = _object_dict(block.get("input"))
        command = _as_str(tool_input.get("command") if tool_input is not None else None)
        events.append(
            TranscriptEvent(
                seq=0,
                kind=EventKind.TOOL_CALL,
                content=command,
                tool_name=_as_str(block.get("name")) or None,
                raw=block,
            )
        )
    return events


def _parse_user_event(data: dict[str, object]) -> list[TranscriptEvent]:
    message = _object_dict(data.get("message"))
    if message is None:
        return []
    events: list[TranscriptEvent] = []
    for block in _content_blocks(message):
        if block.get("type") != "tool_result":
            continue
        events.append(
            TranscriptEvent(
                seq=0,
                kind=EventKind.TOOL_RESULT,
                content=_tool_result_text(block.get("content")),
                tool_name=None,
                raw=block,
            )
        )
    return events


def _parse_result_event(data: dict[str, object]) -> list[TranscriptEvent]:
    return [
        TranscriptEvent(
            seq=0,
            kind=EventKind.RESULT,
            content=_as_str(data.get("result")),
            tool_name=None,
            raw=data,
        )
    ]


def _parse_stream_event(data: dict[str, object]) -> list[TranscriptEvent]:
    event_type = data.get("type")
    if not isinstance(event_type, str):
        return []
    if event_type == "system":
        return _parse_system_event(data)
    if event_type == "assistant":
        return _parse_assistant_event(data)
    if event_type == "user":
        return _parse_user_event(data)
    if event_type == "result":
        return _parse_result_event(data)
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


class ClaudeCodeAdapter(AgentAdapter):
    kind = "claude_code"

    def __init__(self, config: AgentConfig) -> None:
        super().__init__(config)
        if "cli_version" not in config.extra:
            raise ConfigError("missing required extra.cli_version for claude_code adapter")
        if "permission_flag" not in config.extra:
            raise ConfigError("missing required extra.permission_flag for claude_code adapter")

    def install_script(self) -> str:
        version = self.config.extra["cli_version"]
        return f"{_NODE_BOOTSTRAP}npm install -g @anthropic-ai/claude-code@{version}\n"

    def build_command(self, prompt_path: str, model: str, limits: RunLimits) -> list[str]:
        permission_flag = self.config.extra["permission_flag"]
        script = (
            f'claude -p "$(cat {quote_shell(prompt_path)})" '
            f"--output-format stream-json --verbose "
            f"--max-turns {limits.max_turns} --model {quote_shell(model)} {permission_flag}"
        )
        return ["bash", "-lc", script]

    def context_targets(self, strategy: ContextStrategy) -> tuple[str, ...]:
        match strategy:
            case ContextStrategy.NONE:
                return ()
            case ContextStrategy.AGENTS_MD:
                return ("AGENTS.md", "CLAUDE.md")
            case ContextStrategy.SKILLS:
                return (".claude/skills/",)
            case ContextStrategy.OKF:
                return ("okf/", "AGENTS.md", "CLAUDE.md")

    def parse_transcript(self, stdout_path: Path) -> Trajectory:
        lines = _non_empty_lines(stdout_path)
        if not lines:
            raise AgentInvocationError(f"empty claude_code transcript: {stdout_path}")

        parsed_events: list[TranscriptEvent] = []
        skipped = 0
        usage = TokenUsage(0, 0, 0, 0, complete=False)
        reported_cost: float | None = None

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

            if data.get("type") == "result":
                usage = _usage_from_result(data)
                cost = data.get("total_cost_usd")
                if isinstance(cost, (int, float)):
                    reported_cost = float(cost)

            parsed_events.extend(_parse_stream_event(data))

        if skipped / len(lines) > 0.2:
            msg = f"too many unparseable lines in claude_code transcript: {stdout_path}"
            raise AgentInvocationError(msg)
        if not parsed_events:
            msg = f"no events parsed from claude_code transcript: {stdout_path}"
            raise AgentInvocationError(msg)

        dense_events = _dense_events(parsed_events)
        turns = sum(1 for event in dense_events if event.kind == EventKind.ASSISTANT_MESSAGE)
        return Trajectory(
            events=dense_events,
            usage=usage,
            reported_cost_usd=reported_cost,
            turns=turns,
        )
