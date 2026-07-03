"""Echo agent adapter for the walking skeleton."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

from crunch.agents.base import AgentAdapter, quote_shell
from crunch.errors import AgentInvocationError
from crunch.models import EventKind, RunLimits, TokenUsage, Trajectory, TranscriptEvent

_RESULT_JSON = '{"type":"result","cost_usd":0.0,"usage":{"input_tokens":1,"output_tokens":1}}'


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


class EchoAdapter(AgentAdapter):
    kind = "echo"

    def install_script(self) -> str:
        return ""

    def build_command(self, prompt_path: str, model: str, limits: RunLimits) -> list[str]:
        del model, limits
        script = (
            f"cp {quote_shell(prompt_path)} /workspace/ECHO.txt && echo {quote_shell(_RESULT_JSON)}"
        )
        return ["bash", "-lc", script]

    def parse_transcript(self, stdout_path: Path) -> Trajectory:
        for line in stdout_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            try:
                parsed: object = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            data = _object_dict(parsed)
            if data is None or data.get("type") != "result":
                continue
            usage_data = _object_dict(data.get("usage", {})) or {}
            usage = TokenUsage(
                input_tokens=_as_int(usage_data.get("input_tokens", 0)),
                output_tokens=_as_int(usage_data.get("output_tokens", 0)),
                cache_read_tokens=_as_int(usage_data.get("cache_read_tokens", 0)),
                cache_write_tokens=_as_int(usage_data.get("cache_write_tokens", 0)),
                complete=True,
            )
            cost = data.get("cost_usd")
            reported_cost = float(cost) if isinstance(cost, (int, float)) else None
            event = TranscriptEvent(
                seq=1,
                kind=EventKind.RESULT,
                content=stripped,
                tool_name=None,
                raw=data,
            )
            return Trajectory(
                events=(event,),
                usage=usage,
                reported_cost_usd=reported_cost,
                turns=1,
            )
        raise AgentInvocationError(f"no result event found in echo transcript: {stdout_path}")
