"""Tests for crunch.report.tables."""

from __future__ import annotations

import math
import uuid
from pathlib import Path

import pytest
from typer.testing import CliRunner

from crunch.cli import app
from crunch.models import ContextStrategy, RunRecord, RunStatus
from crunch.report.tables import (
    aggregate,
    per_task_rows,
    render_markdown,
    wilson_interval,
)
from crunch.store import ResultsStore

runner = CliRunner()


def _make_run(
    *,
    wave_id: str = "wave-001",
    task_id: str = "echo",
    agent: str = "echo",
    model: str = "echo-1",
    strategy: ContextStrategy = ContextStrategy.NONE,
    status: RunStatus = RunStatus.PASSED,
    cost_usd: float | None = 1.0,
    score: float | None = 1.0,
    input_tokens: int | None = 100,
    output_tokens: int | None = 50,
    run_index: int = 0,
) -> RunRecord:
    return RunRecord(
        run_id=uuid.uuid4().hex,
        wave_id=wave_id,
        task_id=task_id,
        agent=agent,
        model=model,
        context_strategy=strategy,
        run_index=run_index,
        attempt=1,
        harness_version="1.0.0",
        status=status,
        failure_detail=None,
        score=score,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=0,
        cache_write_tokens=0,
        cost_usd=cost_usd,
        cost_source="agent",
        wall_seconds=1.0,
        turns=1,
        run_dir=f"{wave_id}/{task_id}/run",
        started_at="2026-07-01T12:00:00+00:00",
        finished_at="2026-07-01T12:00:01+00:00",
    )


def test_aggregate_hand_computed() -> None:
    records = [
        _make_run(status=RunStatus.PASSED, cost_usd=1.0, score=1.0),
        _make_run(status=RunStatus.PASSED, cost_usd=2.0, score=0.8, run_index=1),
        _make_run(status=RunStatus.PASSED, cost_usd=3.0, score=0.6, run_index=2),
        _make_run(status=RunStatus.FAILED, cost_usd=4.0, score=0.0, run_index=3),
        _make_run(status=RunStatus.FAILED, cost_usd=5.0, score=0.0, run_index=4),
    ]

    cells = aggregate(records)
    assert len(cells) == 1
    cell = cells[0]

    assert cell.n == 5
    assert cell.passed == 3
    assert cell.failed == 2
    assert cell.pass_rate == 0.6
    assert cell.cost_per_resolved_usd == 5.0
    assert math.isclose(cell.pass_variance, 0.3)
    assert cell.mean_score is not None and math.isclose(cell.mean_score, 0.48)
    assert cell.mean_cost_usd is not None and math.isclose(cell.mean_cost_usd, 3.0)


def test_wilson_interval_known_values() -> None:
    assert wilson_interval(0, 0) == (0.0, 1.0)

    low, high = wilson_interval(5, 10)
    assert math.isclose(low, 0.2366, abs_tol=1e-3)
    assert math.isclose(high, 0.7634, abs_tol=1e-3)


def test_zero_pass_cost_is_none_rendered_infinity() -> None:
    records = [
        _make_run(status=RunStatus.FAILED, cost_usd=2.0, score=0.0),
        _make_run(status=RunStatus.FAILED, cost_usd=3.0, score=0.0, run_index=1),
    ]
    cell = aggregate(records)[0]
    assert cell.passed == 0
    assert cell.cost_per_resolved_usd is None

    markdown = render_markdown(
        [cell],
        [],
        {"infra_error_runs": 0, "needs_review_runs": 0, "flagged_tasks": 0},
    )
    assert "∞" in markdown
    assert "| echo | echo-1 | none | 2 | 0.0000 | 0.0000 | 2.5000 | ∞ |" in markdown


def test_excluded_rows_never_reach_aggregate() -> None:
    with pytest.raises(ValueError, match="infra_error"):
        aggregate([_make_run(status=RunStatus.INFRA_ERROR)])

    with pytest.raises(ValueError, match="needs_review"):
        aggregate([_make_run(status=RunStatus.NEEDS_REVIEW)])


def test_per_task_rows_groups_by_task() -> None:
    records = [
        _make_run(task_id="alpha", status=RunStatus.PASSED),
        _make_run(task_id="alpha", status=RunStatus.FAILED, run_index=1),
        _make_run(task_id="beta", status=RunStatus.PASSED),
    ]
    rows = per_task_rows(records)
    assert rows == [
        ("wave-001", "alpha", "echo", "echo-1", "none", 1, 2),
        ("wave-001", "beta", "echo", "echo-1", "none", 1, 1),
    ]


def test_render_markdown_summary_columns() -> None:
    cell = aggregate([_make_run()])[0]
    markdown = render_markdown(
        [cell],
        per_task_rows([_make_run()]),
        {"infra_error_runs": 1, "needs_review_runs": 2, "flagged_tasks": 3},
    )
    header = (
        "| agent | model | strategy | n | pass_rate | mean_score | mean_cost_usd | "
        "cost_per_resolved_usd | mean_tokens_in | mean_tokens_out | pass_variance |"
    )
    assert header in markdown
    assert "infra_error runs: 1" in markdown
    assert "needs_review runs: 2" in markdown
    assert "flagged tasks: 3" in markdown


def _write_config(tmp_path: Path, db_path: Path) -> Path:
    config_path = tmp_path / "crunch.toml"
    config_path.write_text(
        f"""
schema_version = 1

[paths]
waves_dir = "{tmp_path / "waves"}"
runs_dir = "{tmp_path / "runs"}"
db_path = "{db_path}"
git_cache_dir = "{tmp_path / "git-cache"}"
""".strip(),
        encoding="utf-8",
    )
    return config_path


def test_cli_zero_match_exit_2(tmp_path: Path) -> None:
    db_path = tmp_path / "results.db"
    config_path = _write_config(tmp_path, db_path)
    store = ResultsStore(db_path)
    store.init_schema()
    store.insert_wave("wave-001")
    store.upsert_task("wave-001", "echo", "abc123")
    store.close()

    result = runner.invoke(
        app,
        [
            "report",
            "--out",
            str(tmp_path / "report"),
            "--config",
            str(config_path),
            "--wave",
            "wave-999",
        ],
    )
    assert result.exit_code == 2
    assert not (tmp_path / "report" / "report.md").exists()
