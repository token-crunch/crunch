"""Core domain models, enums, and helpers."""

from __future__ import annotations

import enum
from collections.abc import Mapping
from dataclasses import dataclass


class ContextStrategy(enum.StrEnum):
    NONE = "none"
    AGENTS_MD = "agents_md"
    SKILLS = "skills"
    OKF = "okf"


class RunStatus(enum.StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    INFRA_ERROR = "infra_error"
    NEEDS_REVIEW = "needs_review"


class FailureDetail(enum.StrEnum):
    VERIFIER_FAILED = "verifier_failed"
    TIMEOUT = "timeout"
    TURN_LIMIT = "turn_limit"
    BUDGET_EXCEEDED = "budget_exceeded"
    AGENT_CRASH = "agent_crash"
    CONTAINER_ERROR = "container_error"
    API_ERROR = "api_error"
    VERIFIER_ERROR = "verifier_error"
    VERIFIER_FLAKE = "verifier_flake"


class WaveStatus(enum.StrEnum):
    DRAFT = "draft"
    FROZEN = "frozen"
    RETIRED = "retired"
    DISCLOSED = "disclosed"


class EventKind(enum.StrEnum):
    SYSTEM = "system"
    USER_MESSAGE = "user_message"
    ASSISTANT_MESSAGE = "assistant_message"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    RESULT = "result"


@dataclass(frozen=True, slots=True)
class RunKey:
    wave_id: str
    task_id: str
    agent: str
    model: str
    context_strategy: ContextStrategy
    run_index: int
    harness_version: str


@dataclass(frozen=True, slots=True)
class RunLimits:
    wall_clock_seconds: int
    max_turns: int
    budget_usd: float


@dataclass(frozen=True, slots=True)
class TokenUsage:
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    complete: bool


@dataclass(frozen=True, slots=True)
class TranscriptEvent:
    seq: int
    kind: EventKind
    content: str
    tool_name: str | None
    raw: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class Trajectory:
    events: tuple[TranscriptEvent, ...]
    usage: TokenUsage
    reported_cost_usd: float | None
    turns: int


@dataclass(frozen=True, slots=True)
class RunRecord:
    run_id: str
    wave_id: str
    task_id: str
    agent: str
    model: str
    context_strategy: ContextStrategy
    run_index: int
    attempt: int
    harness_version: str
    status: RunStatus
    failure_detail: FailureDetail | None
    score: float | None
    input_tokens: int | None
    output_tokens: int | None
    cache_read_tokens: int | None
    cache_write_tokens: int | None
    cost_usd: float | None
    cost_source: str | None
    wall_seconds: float | None
    turns: int | None
    run_dir: str
    started_at: str
    finished_at: str | None


def model_slug(model: str) -> str:
    """Replace '/' and ':' with '-' (SPEC §10.2)."""
    return model.replace("/", "-").replace(":", "-")
