"""Tests for crunch.report.charts."""

from __future__ import annotations

from pathlib import Path

import matplotlib.pyplot as plt
import pytest

from crunch.models import ContextStrategy
from crunch.report.charts import render_all_charts
from crunch.report.tables import CellAggregate


def _cell(
    *,
    agent: str = "echo",
    model: str = "echo-1",
    strategy: ContextStrategy = ContextStrategy.NONE,
    passed: int = 3,
    failed: int = 1,
    pass_rate: float = 0.75,
    cost_per_resolved_usd: float | None = 1.5,
    mean_tokens_in: float | None = 100.0,
    mean_tokens_out: float | None = 50.0,
) -> CellAggregate:
    return CellAggregate(
        wave_id="wave-001",
        agent=agent,
        model=model,
        strategy=strategy,
        n=passed + failed,
        passed=passed,
        failed=failed,
        pass_rate=pass_rate,
        pass_ci_low=max(0.0, pass_rate - 0.1),
        pass_ci_high=min(1.0, pass_rate + 0.1),
        mean_score=0.8,
        mean_cost_usd=1.0,
        cost_per_resolved_usd=cost_per_resolved_usd,
        mean_tokens_in=mean_tokens_in,
        mean_tokens_out=mean_tokens_out,
        pass_variance=0.1,
    )


def test_all_charts_written(tmp_path: Path) -> None:
    aggregates = [
        _cell(agent="echo", strategy=ContextStrategy.NONE),
        _cell(agent="claude", model="sonnet", strategy=ContextStrategy.AGENTS_MD),
        _cell(agent="codex", model="gpt", strategy=ContextStrategy.SKILLS),
        _cell(agent="opencode", model="glm", strategy=ContextStrategy.OKF),
    ]

    paths = render_all_charts(aggregates, tmp_path)

    assert len(paths) == 8
    stems = {"pass_rate", "cost_per_resolved", "tokens", "variance"}
    for stem in stems:
        png = tmp_path / f"{stem}.png"
        svg = tmp_path / f"{stem}.svg"
        assert png in paths
        assert svg in paths
        assert png.stat().st_size > 0
        assert png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
        assert "<svg" in svg.read_text(encoding="utf-8")


def test_empty_aggregates_raises(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="empty aggregates"):
        render_all_charts([], tmp_path)


def test_infinity_annotation_present(tmp_path: Path) -> None:
    aggregates = [
        _cell(passed=0, failed=2, pass_rate=0.0, cost_per_resolved_usd=None),
    ]

    render_all_charts(aggregates, tmp_path)
    svg = (tmp_path / "cost_per_resolved.svg").read_text(encoding="utf-8")
    assert "∞" in svg


def test_no_figure_leak(tmp_path: Path) -> None:
    aggregates = [_cell(), _cell(agent="claude", model="sonnet")]
    render_all_charts(aggregates, tmp_path)
    assert plt.get_fignums() == []
