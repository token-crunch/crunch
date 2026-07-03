"""Run-matrix expansion, validation, and sequential execution."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import yaml

from crunch import __version__
from crunch.agents.base import AgentConfig, load_agent_config
from crunch.config import HarnessConfig
from crunch.dockerio import DockerClient
from crunch.errors import ConfigError, CrunchError, TaskValidationError
from crunch.models import ContextStrategy, RunKey, RunLimits, RunRecord, RunStatus
from crunch.pricing import ModelPricing, load_pricing
from crunch.runner import RunRequest, execute_run
from crunch.store import ResultsStore
from crunch.taskspec import Task, load_task
from crunch.wave import verify_freeze

_LIMIT_FIELDS = frozenset({"wall_clock_seconds", "max_turns", "budget_usd"})


@dataclass(frozen=True, slots=True)
class MatrixSpec:
    wave: str
    tasks: tuple[str, ...] | None
    agents: tuple[tuple[str, str], ...]
    strategies: tuple[ContextStrategy, ...]
    runs_per_cell: int
    limit_overrides: Mapping[str, float] | None


@dataclass(frozen=True, slots=True)
class MatrixCell:
    task_id: str
    agent: str
    model: str
    strategy: ContextStrategy
    run_index: int


@dataclass(frozen=True, slots=True)
class MatrixSummary:
    total: int
    executed: int
    skipped: int
    passed: int
    failed: int
    infra_error: int


def load_matrix(path: Path) -> MatrixSpec:
    """Load and validate a matrix YAML config."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"unparseable matrix config: {path}: {exc}") from exc
    except OSError as exc:
        raise ConfigError(f"matrix config not found: {path}") from exc

    if not isinstance(raw, dict):
        raise ConfigError("matrix config must be a mapping")

    data = cast(dict[str, Any], raw)
    if data.get("schema_version") != 1:
        raise ConfigError(f"unsupported matrix schema_version: {data.get('schema_version')!r}")

    wave = data.get("wave")
    if not isinstance(wave, str) or not wave:
        raise ConfigError("matrix wave must be a non-empty string")

    tasks = _parse_tasks(data.get("tasks"))
    agents = _parse_agents(data.get("agents"), path)
    strategies = _parse_strategies(data.get("strategies"))
    runs_per_cell = data.get("runs_per_cell")
    if not isinstance(runs_per_cell, int) or runs_per_cell < 1:
        raise ConfigError("matrix runs_per_cell must be a positive integer")

    limit_overrides = _parse_limit_overrides(data.get("limit_overrides"))

    return MatrixSpec(
        wave=wave,
        tasks=tasks,
        agents=agents,
        strategies=strategies,
        runs_per_cell=runs_per_cell,
        limit_overrides=limit_overrides,
    )


def _parse_tasks(raw: object) -> tuple[str, ...] | None:
    if raw is None or raw == "all":
        return None
    if not isinstance(raw, list):
        raise ConfigError('matrix tasks must be "all" or a list of task ids')
    items = cast(list[object], raw)
    task_ids: list[str] = []
    for index, item in enumerate(items):
        if not isinstance(item, str) or not item:
            raise ConfigError(f"matrix tasks[{index}] must be a non-empty string")
        task_ids.append(item)
    if not task_ids:
        raise ConfigError("matrix tasks list must not be empty")
    return tuple(task_ids)


def _parse_agents(raw: object, path: Path) -> tuple[tuple[str, str], ...]:
    if not isinstance(raw, list) or not raw:
        raise ConfigError("matrix agents must be a non-empty list")
    pairs: list[tuple[str, str]] = []
    for index, item in enumerate(cast(list[object], raw)):
        if not isinstance(item, dict):
            raise ConfigError(f"matrix agents[{index}] must be a mapping")
        entry = cast(dict[str, Any], item)
        agent = entry.get("agent")
        model = entry.get("model")
        if not isinstance(agent, str) or not agent:
            raise ConfigError(f"matrix agents[{index}].agent must be a non-empty string")
        if not isinstance(model, str) or not model:
            raise ConfigError(f"matrix agents[{index}].model must be a non-empty string")
        pairs.append((agent, model))
    if len(set(pairs)) != len(pairs):
        raise ConfigError(f"duplicate agent/model pair in matrix config: {path}")
    return tuple(pairs)


def _parse_strategies(raw: object) -> tuple[ContextStrategy, ...]:
    if not isinstance(raw, list) or not raw:
        raise ConfigError("matrix strategies must be a non-empty list")
    strategies: list[ContextStrategy] = []
    for index, item in enumerate(cast(list[object], raw)):
        if not isinstance(item, str):
            raise ConfigError(f"matrix strategies[{index}] must be a string")
        try:
            strategies.append(ContextStrategy(item))
        except ValueError as exc:
            raise ConfigError(f"matrix strategies[{index}] unknown strategy: {item!r}") from exc
    if len(set(strategies)) != len(strategies):
        raise ConfigError("matrix strategies must not contain duplicates")
    return tuple(strategies)


def _parse_limit_overrides(raw: object) -> Mapping[str, float] | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ConfigError("matrix limit_overrides must be a mapping")
    overrides: dict[str, float] = {}
    for key_obj, value in cast(dict[object, object], raw).items():
        if not isinstance(key_obj, str):
            raise ConfigError("matrix limit_overrides keys must be strings")
        if key_obj not in _LIMIT_FIELDS:
            raise ConfigError(f"matrix limit_overrides unknown field: {key_obj}")
        if not isinstance(value, (int, float)):
            raise ConfigError(f"matrix limit_overrides.{key_obj} must be a number")
        overrides[key_obj] = float(value)
    return overrides


def effective_limits(task: Task, overrides: Mapping[str, float] | None) -> RunLimits:
    """Apply matrix limit overrides; overrides may only lower task limits."""
    base = task.limits
    if not overrides:
        return base

    wall = base.wall_clock_seconds
    turns = base.max_turns
    budget = base.budget_usd

    if "wall_clock_seconds" in overrides:
        override = int(overrides["wall_clock_seconds"])
        if override > wall:
            raise ConfigError("wall_clock_seconds override cannot raise limit")
        wall = override
    if "max_turns" in overrides:
        override = int(overrides["max_turns"])
        if override > turns:
            raise ConfigError("max_turns override cannot raise limit")
        turns = override
    if "budget_usd" in overrides:
        override = float(overrides["budget_usd"])
        if override > budget:
            raise ConfigError("budget_usd override cannot raise limit")
        budget = override

    return RunLimits(wall_clock_seconds=wall, max_turns=turns, budget_usd=budget)


def expand_matrix(
    spec: MatrixSpec,
    wave_dir: Path,
    agent_configs: Mapping[str, AgentConfig],
    pricing: Mapping[str, ModelPricing],
) -> list[MatrixCell]:
    """Expand a matrix spec into cells after validating wave, models, and strategies."""
    _require_frozen_wave(spec, wave_dir)
    tasks_dir = wave_dir / "tasks"
    if not tasks_dir.is_dir():
        raise ConfigError(f"wave {spec.wave!r} has no tasks directory")

    task_ids = _resolve_task_ids(spec, tasks_dir)
    loaded_tasks = _load_wave_tasks(task_ids, tasks_dir)
    _validate_agent_models(spec, agent_configs, pricing)
    _validate_strategy_artifacts(task_ids, loaded_tasks, spec.strategies)
    _validate_limit_overrides(loaded_tasks, spec.limit_overrides)
    return _build_cells(task_ids, spec)


def _require_frozen_wave(spec: MatrixSpec, wave_dir: Path) -> None:
    if wave_dir.name != spec.wave:
        msg = f"wave directory {wave_dir.name!r} does not match matrix wave {spec.wave!r}"
        raise ConfigError(msg)
    if not verify_freeze(wave_dir):
        raise ConfigError(f"wave {spec.wave!r} is not frozen")


def _resolve_task_ids(spec: MatrixSpec, tasks_dir: Path) -> list[str]:
    if spec.tasks is None:
        task_ids = sorted(entry.name for entry in tasks_dir.iterdir() if entry.is_dir())
    else:
        task_ids = sorted(spec.tasks)
        for task_id in task_ids:
            if not (tasks_dir / task_id).is_dir():
                raise ConfigError(f"task {task_id!r} not found in wave {spec.wave!r}")
    if not task_ids:
        raise ConfigError(f"wave {spec.wave!r} has no tasks")
    return task_ids


def _load_wave_tasks(task_ids: list[str], tasks_dir: Path) -> dict[str, Task]:
    return {task_id: load_task(tasks_dir / task_id) for task_id in task_ids}


def _validate_agent_models(
    spec: MatrixSpec,
    agent_configs: Mapping[str, AgentConfig],
    pricing: Mapping[str, ModelPricing],
) -> None:
    for agent_name, model in spec.agents:
        if agent_name not in agent_configs:
            raise ConfigError(f"unknown agent {agent_name!r} in matrix config")
        agent_config = agent_configs[agent_name]
        if model not in agent_config.models:
            raise ConfigError(f"model {model!r} is not configured for agent {agent_name!r}")
        if model not in pricing:
            raise ConfigError(f"model {model!r} is not in the pricing table")


def _validate_strategy_artifacts(
    task_ids: list[str],
    loaded_tasks: Mapping[str, Task],
    strategies: tuple[ContextStrategy, ...],
) -> None:
    strategy_errors: list[str] = []
    for task_id in task_ids:
        task = loaded_tasks[task_id]
        for strategy in strategies:
            if not _strategy_available(task, strategy):
                strategy_errors.append(
                    f"task {task_id}: context artifact missing for strategy {strategy.value}"
                )
    if strategy_errors:
        raise TaskValidationError(strategy_errors)


def _validate_limit_overrides(
    loaded_tasks: Mapping[str, Task],
    overrides: Mapping[str, float] | None,
) -> None:
    if not overrides:
        return
    for task in loaded_tasks.values():
        effective_limits(task, overrides)


def _build_cells(task_ids: list[str], spec: MatrixSpec) -> list[MatrixCell]:
    cells: list[MatrixCell] = []
    for task_id in sorted(task_ids):
        for agent_name, model in sorted(spec.agents):
            for strategy in sorted(spec.strategies, key=lambda item: item.value):
                for run_index in range(spec.runs_per_cell):
                    cells.append(
                        MatrixCell(
                            task_id=task_id,
                            agent=agent_name,
                            model=model,
                            strategy=strategy,
                            run_index=run_index,
                        )
                    )
    return cells


def _strategy_available(task: Task, strategy: ContextStrategy) -> bool:
    match strategy:
        case ContextStrategy.NONE:
            return True
        case ContextStrategy.AGENTS_MD:
            return task.context.agents_md is not None
        case ContextStrategy.SKILLS:
            return task.context.skills_dir is not None
        case ContextStrategy.OKF:
            return task.context.okf_dir is not None


def _cell_run_key(spec: MatrixSpec, cell: MatrixCell) -> RunKey:
    return RunKey(
        wave_id=spec.wave,
        task_id=cell.task_id,
        agent=cell.agent,
        model=cell.model,
        context_strategy=cell.strategy,
        run_index=cell.run_index,
        harness_version=__version__,
    )


def _load_agent_configs(agents_dir: Path, spec: MatrixSpec) -> dict[str, AgentConfig]:
    configs: dict[str, AgentConfig] = {}
    for agent_name, _model in spec.agents:
        if agent_name in configs:
            continue
        configs[agent_name] = load_agent_config(agents_dir / f"{agent_name}.yaml")
    return configs


def _count_record(record: RunRecord) -> tuple[int, int, int]:
    if record.status == RunStatus.PASSED:
        return 1, 0, 0
    if record.status == RunStatus.FAILED:
        return 0, 1, 0
    if record.status == RunStatus.INFRA_ERROR:
        return 0, 0, 1
    return 0, 0, 0


def _run_cell(
    cell: MatrixCell,
    spec: MatrixSpec,
    wave_dir: Path,
    agent_configs: Mapping[str, AgentConfig],
    cfg: HarnessConfig,
    store: ResultsStore,
    docker: DockerClient,
    sleep: Callable[[float], None],
) -> tuple[int, int, int]:
    task = load_task(wave_dir / "tasks" / cell.task_id)
    request = RunRequest(
        task=task,
        agent_config=agent_configs[cell.agent],
        model=cell.model,
        strategy=cell.strategy,
        run_index=cell.run_index,
        limits=effective_limits(task, spec.limit_overrides),
    )
    try:
        record = execute_run(request, spec.wave, cfg, store, docker, sleep=sleep)
    except KeyboardInterrupt:
        raise
    except CrunchError:
        return 0, 0, 1
    return _count_record(record)


def run_matrix(
    spec: MatrixSpec,
    cfg: HarnessConfig,
    store: ResultsStore,
    docker: DockerClient,
    *,
    resume: bool,
    dry_run: bool,
    sleep: Callable[[float], None],
) -> MatrixSummary:
    """Expand, validate, and execute a matrix sequentially."""
    wave_dir = cfg.waves_dir / spec.wave
    agent_configs = _load_agent_configs(cfg.agents_dir, spec)
    pricing = load_pricing(cfg.pricing_file)
    cells = expand_matrix(spec, wave_dir, agent_configs, pricing)

    if dry_run:
        return MatrixSummary(
            total=len(cells), executed=0, skipped=0, passed=0, failed=0, infra_error=0
        )

    executed = skipped = passed = failed = infra_error = 0
    for cell in cells:
        key = _cell_run_key(spec, cell)
        if resume and store.has_valid_run(key):
            skipped += 1
            continue
        cell_passed, cell_failed, cell_infra = _run_cell(
            cell, spec, wave_dir, agent_configs, cfg, store, docker, sleep
        )
        executed += 1
        passed += cell_passed
        failed += cell_failed
        infra_error += cell_infra

    return MatrixSummary(
        total=len(cells),
        executed=executed,
        skipped=skipped,
        passed=passed,
        failed=failed,
        infra_error=infra_error,
    )
