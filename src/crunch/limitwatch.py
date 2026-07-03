"""Stream watcher enforcing per-run turn and budget limits."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import cast

from crunch.models import EventKind, FailureDetail, RunLimits, TranscriptEvent


class LimitWatcher:
    def __init__(self, limits: RunLimits, kill: Callable[[], None]) -> None:
        self._limits = limits
        self._kill = kill
        self._breached: FailureDetail | None = None
        self._killed = False
        self._assistant_turns = 0
        self._cumulative_cost_usd = 0.0

    def observe(self, event: TranscriptEvent) -> None:
        if self._breached is not None:
            return

        if event.kind == EventKind.ASSISTANT_MESSAGE:
            self._assistant_turns += 1
            if self._assistant_turns >= self._limits.max_turns:
                self._record_breach(FailureDetail.TURN_LIMIT)

        cost = event.raw.get("cost_usd")
        if isinstance(cost, (int, float)):
            self._cumulative_cost_usd = float(cost)
            if self._cumulative_cost_usd > self._limits.budget_usd:
                self._record_breach(FailureDetail.BUDGET_EXCEEDED)
            return

        usage = event.raw.get("usage")
        if isinstance(usage, Mapping):
            usage_map = cast(Mapping[str, object], usage)
            usage_cost = usage_map.get("cost_usd")
            if isinstance(usage_cost, (int, float)):
                self._cumulative_cost_usd = float(usage_cost)
                if self._cumulative_cost_usd > self._limits.budget_usd:
                    self._record_breach(FailureDetail.BUDGET_EXCEEDED)

    @property
    def breached(self) -> FailureDetail | None:
        return self._breached

    def _record_breach(self, detail: FailureDetail) -> None:
        if self._breached is not None:
            return
        self._breached = detail
        if not self._killed:
            self._killed = True
            self._kill()
