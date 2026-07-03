"""Tests for limit enforcement during agent runs."""

from __future__ import annotations

from crunch.limitwatch import LimitWatcher
from crunch.models import EventKind, FailureDetail, RunLimits, TranscriptEvent


def _event(
    kind: EventKind,
    *,
    cost_usd: float | None = None,
    seq: int = 1,
) -> TranscriptEvent:
    raw: dict[str, object] = {"type": kind.value}
    if cost_usd is not None:
        raw["cost_usd"] = cost_usd
    return TranscriptEvent(
        seq=seq,
        kind=kind,
        content="",
        tool_name=None,
        raw=raw,
    )


def test_turn_limit_kills() -> None:
    kills: list[str] = []

    watcher = LimitWatcher(
        RunLimits(wall_clock_seconds=300, max_turns=3, budget_usd=1.0),
        lambda: kills.append("kill"),
    )

    for seq in range(1, 4):
        watcher.observe(_event(EventKind.ASSISTANT_MESSAGE, seq=seq))

    assert watcher.breached == FailureDetail.TURN_LIMIT
    assert kills == ["kill"]


def test_budget_limit_kills() -> None:
    kills: list[str] = []

    watcher = LimitWatcher(
        RunLimits(wall_clock_seconds=300, max_turns=10, budget_usd=0.50),
        lambda: kills.append("kill"),
    )
    watcher.observe(_event(EventKind.RESULT, cost_usd=0.75))

    assert watcher.breached == FailureDetail.BUDGET_EXCEEDED
    assert kills == ["kill"]
