"""Report aggregation and Markdown table rendering."""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import groupby

from crunch.models import ContextStrategy, RunRecord, RunStatus

_SUMMARY_COLUMNS = (
    "agent",
    "model",
    "strategy",
    "n",
    "pass_rate",
    "mean_score",
    "mean_cost_usd",
    "cost_per_resolved_usd",
    "mean_tokens_in",
    "mean_tokens_out",
    "pass_variance",
)

_PER_TASK_COLUMNS = ("wave", "task", "agent", "model", "strategy", "passed", "n")

_WILSON_Z = 1.96


@dataclass(frozen=True, slots=True)
class CellAggregate:
    wave_id: str
    agent: str
    model: str
    strategy: ContextStrategy
    n: int
    passed: int
    failed: int
    pass_rate: float
    pass_ci_low: float
    pass_ci_high: float
    mean_score: float | None
    mean_cost_usd: float | None
    cost_per_resolved_usd: float | None
    mean_tokens_in: float | None
    mean_tokens_out: float | None
    pass_variance: float


def wilson_interval(passes: int, n: int) -> tuple[float, float]:
    """Wilson score 95% interval for a binomial proportion."""
    if n == 0:
        return (0.0, 1.0)
    p = passes / n
    z2 = _WILSON_Z * _WILSON_Z
    denom = 1.0 + z2 / n
    centre = (p + z2 / (2.0 * n)) / denom
    margin = _WILSON_Z * math.sqrt(p * (1.0 - p) / n + z2 / (4.0 * n * n)) / denom
    return (centre - margin, centre + margin)


def _validate_counted(record: RunRecord) -> None:
    if record.status in (RunStatus.INFRA_ERROR, RunStatus.NEEDS_REVIEW):
        msg = f"aggregate received excluded status {record.status.value!r}"
        raise ValueError(msg)


def _mean(values: Sequence[float | int]) -> float | None:
    if not values:
        return None
    return statistics.mean(values)


def _pass_variance(outcomes: Sequence[int]) -> float:
    if len(outcomes) <= 1:
        return 0.0
    return statistics.variance(outcomes)


def _aggregate_cell(
    wave_id: str,
    agent: str,
    model: str,
    strategy: ContextStrategy,
    items: Sequence[RunRecord],
) -> CellAggregate:
    passed = sum(1 for record in items if record.status == RunStatus.PASSED)
    failed = sum(1 for record in items if record.status == RunStatus.FAILED)
    outcomes = [1 if record.status == RunStatus.PASSED else 0 for record in items]
    trials = passed + failed
    pass_rate = passed / trials if trials else 0.0
    ci_low, ci_high = wilson_interval(passed, trials)
    total_cost = sum(record.cost_usd or 0.0 for record in items)

    return CellAggregate(
        wave_id=wave_id,
        agent=agent,
        model=model,
        strategy=strategy,
        n=len(items),
        passed=passed,
        failed=failed,
        pass_rate=pass_rate,
        pass_ci_low=ci_low,
        pass_ci_high=ci_high,
        mean_score=_mean([record.score for record in items if record.score is not None]),
        mean_cost_usd=_mean([record.cost_usd for record in items if record.cost_usd is not None]),
        cost_per_resolved_usd=total_cost / passed if passed > 0 else None,
        mean_tokens_in=_mean(
            [record.input_tokens for record in items if record.input_tokens is not None]
        ),
        mean_tokens_out=_mean(
            [record.output_tokens for record in items if record.output_tokens is not None]
        ),
        pass_variance=_pass_variance(outcomes),
    )


def aggregate(records: Sequence[RunRecord]) -> list[CellAggregate]:
    """Group counted runs into per-cell aggregates."""
    groups: dict[tuple[str, str, str, ContextStrategy], list[RunRecord]] = defaultdict(list)
    for record in records:
        _validate_counted(record)
        key = (record.wave_id, record.agent, record.model, record.context_strategy)
        groups[key].append(record)

    return [
        _aggregate_cell(wave_id, agent, model, strategy, items)
        for (wave_id, agent, model, strategy), items in sorted(groups.items())
    ]


def per_task_rows(records: Sequence[RunRecord]) -> list[tuple[str, str, str, str, str, int, int]]:
    """Return per-task pass counts grouped by wave, task, agent, model, and strategy."""
    groups: dict[tuple[str, str, str, str, ContextStrategy], list[RunRecord]] = defaultdict(list)
    for record in records:
        _validate_counted(record)
        key = (
            record.wave_id,
            record.task_id,
            record.agent,
            record.model,
            record.context_strategy,
        )
        groups[key].append(record)

    rows: list[tuple[str, str, str, str, str, int, int]] = []
    for (wave_id, task_id, agent, model, strategy), items in sorted(groups.items()):
        passed = sum(1 for record in items if record.status == RunStatus.PASSED)
        rows.append((wave_id, task_id, agent, model, strategy.value, passed, len(items)))
    return rows


def _markdown_table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def _format_float(value: float | None) -> str:
    if value is None:
        return ""
    return f"{value:.4f}"


def _format_cost_per_resolved(value: float | None) -> str:
    if value is None:
        return "∞"
    return f"{value:.4f}"


def _summary_row(aggregate: CellAggregate) -> list[str]:
    return [
        aggregate.agent,
        aggregate.model,
        aggregate.strategy.value,
        str(aggregate.n),
        f"{aggregate.pass_rate:.4f}",
        _format_float(aggregate.mean_score),
        _format_float(aggregate.mean_cost_usd),
        _format_cost_per_resolved(aggregate.cost_per_resolved_usd),
        _format_float(aggregate.mean_tokens_in),
        _format_float(aggregate.mean_tokens_out),
        f"{aggregate.pass_variance:.4f}",
    ]


def render_markdown(
    aggregates: Sequence[CellAggregate],
    per_task: Sequence[tuple[str, str, str, str, str, int, int]],
    hygiene: Mapping[str, int],
) -> str:
    """Render publication-ready Markdown for summary, per-task, and hygiene sections."""
    sections: list[str] = ["# Crunch Report", ""]

    sorted_aggregates = sorted(
        aggregates,
        key=lambda cell: (cell.wave_id, cell.agent, cell.model, cell.strategy.value),
    )
    for wave_id, wave_cells in groupby(sorted_aggregates, key=lambda cell: cell.wave_id):
        sections.extend([f"## Wave {wave_id}", ""])
        summary_rows = [_summary_row(cell) for cell in wave_cells]
        sections.append(_markdown_table(_SUMMARY_COLUMNS, summary_rows))
        sections.append("")

    sections.extend(["## Per-task breakdown", ""])
    per_task_rows_md = [
        [wave, task, agent, model, strategy, str(passed), str(n)]
        for wave, task, agent, model, strategy, passed, n in per_task
    ]
    sections.append(_markdown_table(_PER_TASK_COLUMNS, per_task_rows_md))
    sections.append("")

    sections.extend(
        [
            "## Data hygiene",
            "",
            f"- infra_error runs: {hygiene['infra_error_runs']}",
            f"- needs_review runs: {hygiene['needs_review_runs']}",
            f"- flagged tasks: {hygiene['flagged_tasks']}",
            "",
        ]
    )
    return "\n".join(sections)
