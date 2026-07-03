"""Tests for run-matrix expansion and execution."""

from __future__ import annotations

import hashlib
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast
from unittest.mock import patch

import pytest

from crunch import __version__
from crunch.agents.base import AgentConfig, load_agent_config
from crunch.config import HarnessConfig
from crunch.dockerio import DockerClient
from crunch.errors import ConfigError, CrunchError, TaskValidationError
from crunch.matrix import (
    MatrixCell,
    MatrixSpec,
    MatrixSummary,
    effective_limits,
    expand_matrix,
    load_matrix,
    run_matrix,
)
from crunch.models import ContextStrategy, RunKey, RunRecord, RunStatus
from crunch.pricing import load_pricing
from crunch.runner import RunRequest
from crunch.store import ResultsStore
from crunch.taskspec import load_task
from crunch.wave import freeze_wave

REPO_ROOT = Path(__file__).parent.parent
PRICING = REPO_ROOT / "configs" / "pricing.yaml"
AGENTS_DIR = REPO_ROOT / "configs" / "agents"
EXAMPLE_TASK = REPO_ROOT / "examples" / "waves" / "wave-000-example" / "tasks" / "echo-roundtrip"
VALID_MINIMAL = REPO_ROOT / "tests" / "fixtures" / "tasks" / "valid-minimal"


def _harness_config(tmp_path: Path) -> HarnessConfig:
    agents_dir = tmp_path / "agents"
    agents_dir.mkdir()
    for name in ("claude-code", "codex-cli", "opencode"):
        shutil.copy2(AGENTS_DIR / f"{name}.yaml", agents_dir / f"{name}.yaml")
    return HarnessConfig(
        waves_dir=tmp_path / "waves",
        runs_dir=tmp_path / "runs",
        db_path=tmp_path / "results.db",
        git_cache_dir=tmp_path / "git-cache",
        agents_dir=agents_dir,
        pricing_file=PRICING,
        docker_binary="docker",
        docker_memory="8g",
        docker_cpus=4.0,
        docker_pids_limit=4096,
        max_infra_retries=2,
        backoff_seconds=30,
        keep_workspace_tarball=True,
    )


def _write_minimal_task(
    task_dir: Path,
    *,
    task_id: str,
    budget_usd: float = 5.0,
    with_skills: bool = True,
) -> None:
    task_dir.mkdir(parents=True)
    (task_dir / "prompt.md").write_text("Do the thing.\n", encoding="utf-8")
    shutil.copy2(VALID_MINIMAL / "repo.tar.gz", task_dir / "repo.tar.gz")
    (task_dir / "environment").mkdir()
    (task_dir / "environment" / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (task_dir / "verifier").mkdir()
    (task_dir / "verifier" / "verify.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (task_dir / "context").mkdir()
    (task_dir / "context" / "AGENTS.md").write_text("# rules\n", encoding="utf-8")
    if with_skills:
        skills = task_dir / "context" / "skills"
        skills.mkdir()
        (skills / "rule.md").write_text("lint\n", encoding="utf-8")
    context_block = "  agents_md: context/AGENTS.md\n"
    if with_skills:
        context_block += "  skills_dir: context/skills\n"
    tarball_hash = hashlib.sha256((task_dir / "repo.tar.gz").read_bytes()).hexdigest()
    (task_dir / "task.yaml").write_text(
        f"""schema_version: 1
task_id: {task_id}
title: "Task {task_id}"
repo:
  tarball: repo.tar.gz
  tarball_sha256: "{tarball_hash}"
prompt_file: prompt.md
environment:
  dockerfile: environment/Dockerfile
verifier:
  entrypoint: verifier/verify.sh
  timeout_seconds: 300
  partial_credit: false
limits:
  wall_clock_seconds: 1800
  max_turns: 50
  budget_usd: {budget_usd:.2f}
context:
{context_block}tags: [test]
""",
        encoding="utf-8",
    )


def _freeze_two_task_wave(tmp_path: Path, wave_id: str = "wave-001") -> Path:
    wave_dir = tmp_path / "waves" / wave_id
    wave_dir.mkdir(parents=True)
    (wave_dir / "tasks").mkdir()
    (wave_dir / "wave.yaml").write_text(
        f"schema_version: 1\nwave_id: {wave_id}\n",
        encoding="utf-8",
    )
    _write_minimal_task(wave_dir / "tasks" / "alpha-task", task_id="alpha-task")
    _write_minimal_task(wave_dir / "tasks" / "beta-task", task_id="beta-task")
    store = ResultsStore(tmp_path / "results.db")
    store.init_schema()
    store.insert_wave(wave_id)
    freeze_wave(wave_dir, PRICING, store)
    store.close()
    return wave_dir


def _example_matrix_spec() -> MatrixSpec:
    return MatrixSpec(
        wave="wave-001",
        tasks=None,
        agents=(
            ("claude-code", "claude-sonnet-4-6"),
            ("codex-cli", "gpt-5.3-codex"),
            ("opencode", "deepseek/deepseek-v3.2"),
        ),
        strategies=(
            ContextStrategy.NONE,
            ContextStrategy.AGENTS_MD,
            ContextStrategy.SKILLS,
        ),
        runs_per_cell=5,
        limit_overrides={"budget_usd": 3.0},
    )


def _agent_configs() -> dict[str, AgentConfig]:
    return {
        name: load_agent_config(AGENTS_DIR / f"{name}.yaml")
        for name in ("claude-code", "codex-cli", "opencode")
    }


def test_expand_deterministic_and_complete(tmp_path: Path) -> None:
    wave_dir = _freeze_two_task_wave(tmp_path)
    spec = _example_matrix_spec()
    pricing = load_pricing(PRICING)
    first = expand_matrix(spec, wave_dir, _agent_configs(), pricing)
    second = expand_matrix(spec, wave_dir, _agent_configs(), pricing)

    assert len(first) == 90
    assert first == second

    assert first[0] == MatrixCell(
        task_id="alpha-task",
        agent="claude-code",
        model="claude-sonnet-4-6",
        strategy=ContextStrategy.AGENTS_MD,
        run_index=0,
    )
    assert first[-1] == MatrixCell(
        task_id="beta-task",
        agent="opencode",
        model="deepseek/deepseek-v3.2",
        strategy=ContextStrategy.SKILLS,
        run_index=4,
    )


def test_unfrozen_wave_rejected(tmp_path: Path) -> None:
    wave_dir = tmp_path / "waves" / "wave-001"
    wave_dir.mkdir(parents=True)
    (wave_dir / "tasks").mkdir()
    _write_minimal_task(wave_dir / "tasks" / "alpha-task", task_id="alpha-task")
    spec = _example_matrix_spec()

    with pytest.raises(ConfigError, match="not frozen"):
        expand_matrix(spec, wave_dir, _agent_configs(), load_pricing(PRICING))


def test_model_not_in_agent_config_rejected(tmp_path: Path) -> None:
    wave_dir = _freeze_two_task_wave(tmp_path)
    spec = MatrixSpec(
        wave="wave-001",
        tasks=None,
        agents=(("claude-code", "gpt-5.3-codex"),),
        strategies=(ContextStrategy.NONE,),
        runs_per_cell=1,
        limit_overrides=None,
    )

    with pytest.raises(ConfigError, match="not configured for agent"):
        expand_matrix(spec, wave_dir, _agent_configs(), load_pricing(PRICING))


def test_strategy_missing_artifact_rejected(tmp_path: Path) -> None:
    wave_dir = tmp_path / "waves" / "wave-001"
    wave_dir.mkdir(parents=True)
    (wave_dir / "tasks").mkdir()
    (wave_dir / "wave.yaml").write_text("schema_version: 1\nwave_id: wave-001\n", encoding="utf-8")
    _write_minimal_task(wave_dir / "tasks" / "no-skills", task_id="no-skills", with_skills=False)
    store = ResultsStore(tmp_path / "results.db")
    store.init_schema()
    store.insert_wave("wave-001")
    freeze_wave(wave_dir, PRICING, store)
    store.close()

    spec = MatrixSpec(
        wave="wave-001",
        tasks=("no-skills",),
        agents=(("claude-code", "claude-sonnet-4-6"),),
        strategies=(ContextStrategy.SKILLS,),
        runs_per_cell=1,
        limit_overrides=None,
    )

    with pytest.raises(TaskValidationError, match="context artifact missing"):
        expand_matrix(spec, wave_dir, _agent_configs(), load_pricing(PRICING))


def test_override_cannot_raise_limit(tmp_path: Path) -> None:
    task_dir = tmp_path / "cap-task"
    _write_minimal_task(task_dir, task_id="cap-task", budget_usd=5.0)
    task = load_task(task_dir)

    with pytest.raises(ConfigError, match="budget_usd override cannot raise limit"):
        effective_limits(task, {"budget_usd": 99.0})


@dataclass
class FakeStore:
    valid_keys: set[RunKey] = field(default_factory=set)

    def has_valid_run(self, key: RunKey) -> bool:
        return key in self.valid_keys


def _passed_record(request: RunRequest) -> RunRecord:
    return RunRecord(
        run_id="r1",
        wave_id="wave-001",
        task_id=request.task.task_id,
        agent=request.agent_config.name,
        model=request.model,
        context_strategy=request.strategy,
        run_index=request.run_index,
        attempt=1,
        harness_version=__version__,
        status=RunStatus.PASSED,
        failure_detail=None,
        score=1.0,
        input_tokens=1,
        output_tokens=1,
        cache_read_tokens=0,
        cache_write_tokens=0,
        cost_usd=0.0,
        cost_source="pricing_table",
        wall_seconds=1.0,
        turns=1,
        run_dir="runs/x",
        started_at="2026-01-01T00:00:00+00:00",
        finished_at="2026-01-01T00:00:01+00:00",
    )


def _cell_from_request(request: RunRequest) -> MatrixCell:
    return MatrixCell(
        task_id=request.task.task_id,
        agent=request.agent_config.name,
        model=request.model,
        strategy=request.strategy,
        run_index=request.run_index,
    )


def test_resume_skips_valid_runs(tmp_path: Path) -> None:
    cfg = _harness_config(tmp_path)
    _freeze_two_task_wave(tmp_path)
    spec = MatrixSpec(
        wave="wave-001",
        tasks=("alpha-task",),
        agents=(("claude-code", "claude-sonnet-4-6"),),
        strategies=(ContextStrategy.NONE,),
        runs_per_cell=2,
        limit_overrides=None,
    )
    wave_dir = cfg.waves_dir / "wave-001"
    cells = expand_matrix(spec, wave_dir, _agent_configs(), load_pricing(PRICING))
    assert len(cells) == 2

    skip_key = RunKey(
        wave_id="wave-001",
        task_id="alpha-task",
        agent="claude-code",
        model="claude-sonnet-4-6",
        context_strategy=ContextStrategy.NONE,
        run_index=0,
        harness_version=__version__,
    )
    store = FakeStore(valid_keys={skip_key})
    docker = DockerClient("docker")
    executed_cells: list[MatrixCell] = []

    def fake_execute_run(
        request: RunRequest,
        wave_id: str,
        harness_cfg: HarnessConfig,
        results_store: FakeStore,
        docker_client: DockerClient,
        *,
        sleep: Callable[[float], None],
    ) -> RunRecord:
        del wave_id, harness_cfg, results_store, docker_client, sleep
        executed_cells.append(_cell_from_request(request))
        return _passed_record(request)

    with patch("crunch.matrix.execute_run", side_effect=fake_execute_run):
        summary = run_matrix(
            spec,
            cfg,
            cast(ResultsStore, store),
            docker,
            resume=True,
            dry_run=False,
            sleep=lambda _s: None,
        )

    assert summary.total == 2
    assert summary.executed == 1
    assert summary.skipped == 1
    assert summary.passed == 1
    assert executed_cells == [cells[1]]


def test_one_run_crash_does_not_abort(tmp_path: Path) -> None:
    cfg = _harness_config(tmp_path)
    _freeze_two_task_wave(tmp_path)
    spec = MatrixSpec(
        wave="wave-001",
        tasks=("alpha-task",),
        agents=(("claude-code", "claude-sonnet-4-6"),),
        strategies=(ContextStrategy.NONE,),
        runs_per_cell=3,
        limit_overrides=None,
    )
    store = FakeStore()
    docker = DockerClient("docker")
    call_log: list[int] = []

    def fake_execute_run(
        request: RunRequest,
        wave_id: str,
        harness_cfg: HarnessConfig,
        results_store: FakeStore,
        docker_client: DockerClient,
        *,
        sleep: Callable[[float], None],
    ) -> RunRecord:
        del wave_id, harness_cfg, results_store, docker_client, sleep
        call_log.append(request.run_index)
        if request.run_index == 1:
            raise CrunchError("boom")
        return _passed_record(request)

    with patch("crunch.matrix.execute_run", side_effect=fake_execute_run):
        summary = run_matrix(
            spec,
            cfg,
            cast(ResultsStore, store),
            docker,
            resume=False,
            dry_run=False,
            sleep=lambda _s: None,
        )

    assert summary.total == 3
    assert summary.executed == 3
    assert summary.infra_error == 1
    assert summary.passed == 2
    assert call_log == [0, 1, 2]


def test_load_matrix_example_yaml() -> None:
    spec = load_matrix(REPO_ROOT / "configs" / "matrix.example.yaml")
    assert spec.wave == "wave-001"
    assert spec.tasks is None
    assert spec.runs_per_cell == 5
    assert spec.limit_overrides == {"budget_usd": 3.0}


def test_dry_run_does_not_execute(tmp_path: Path) -> None:
    cfg = _harness_config(tmp_path)
    _freeze_two_task_wave(tmp_path)
    spec = MatrixSpec(
        wave="wave-001",
        tasks=("alpha-task",),
        agents=(("claude-code", "claude-sonnet-4-6"),),
        strategies=(ContextStrategy.NONE,),
        runs_per_cell=1,
        limit_overrides=None,
    )
    store = FakeStore()
    docker = DockerClient("docker")

    with patch("crunch.matrix.execute_run") as execute_mock:
        summary = run_matrix(
            spec,
            cfg,
            cast(ResultsStore, store),
            docker,
            resume=False,
            dry_run=True,
            sleep=lambda _s: None,
        )

    execute_mock.assert_not_called()
    assert summary == MatrixSummary(
        total=1,
        executed=0,
        skipped=0,
        passed=0,
        failed=0,
        infra_error=0,
    )
