"""Context-strategy artifact injection into workspaces."""

from __future__ import annotations

import shutil
from pathlib import Path

from crunch import workspace as workspace_mod
from crunch.agents.base import AgentAdapter
from crunch.errors import TaskValidationError
from crunch.models import ContextStrategy
from crunch.taskspec import Task

_OKF_POINTER = (
    "This repository ships an Open Knowledge Format bundle in ./okf/ "
    "— consult it before making changes."
)


def inject_context(
    task: Task,
    strategy: ContextStrategy,
    ws: Path,
    adapter: AgentAdapter,
) -> tuple[Path, ...]:
    """Copy strategy artifacts into the workspace and commit them."""
    if strategy == ContextStrategy.NONE:
        return ()

    targets = adapter.context_targets(strategy)
    created = _inject_for_strategy(task, strategy, ws, targets)
    workspace_mod.commit_all(ws, "crunch: inject context")
    return tuple(created)


def _inject_for_strategy(
    task: Task,
    strategy: ContextStrategy,
    ws: Path,
    targets: tuple[str, ...],
) -> list[Path]:
    match strategy:
        case ContextStrategy.AGENTS_MD:
            source = _require_artifact(task, strategy, task.context.agents_md)
            return _inject_file_targets(source, ws, targets)
        case ContextStrategy.SKILLS:
            source = _require_artifact(task, strategy, task.context.skills_dir)
            return _inject_dir_targets(source, ws, targets)
        case ContextStrategy.OKF:
            source = _require_artifact(task, strategy, task.context.okf_dir)
            return _inject_okf(source, ws, targets)
        case ContextStrategy.NONE:
            return []


def _require_artifact[T](task: Task, strategy: ContextStrategy, source: T | None) -> T:
    if source is None:
        raise TaskValidationError([_missing_artifact_message(task.task_id, strategy)])
    return source


def _inject_file_targets(source: Path, ws: Path, targets: tuple[str, ...]) -> list[Path]:
    created: list[Path] = []
    for target in targets:
        dest = ws / target
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, dest)
        created.append(dest.resolve())
    return created


def _inject_dir_targets(source: Path, ws: Path, targets: tuple[str, ...]) -> list[Path]:
    created: list[Path] = []
    for target in targets:
        dest = ws / target
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(source, dest)
        created.append(dest.resolve())
    return created


def _inject_okf(source: Path, ws: Path, targets: tuple[str, ...]) -> list[Path]:
    created: list[Path] = []
    for target in targets:
        if target.endswith("/"):
            dest = ws / target.rstrip("/")
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(source, dest)
            created.append(dest.resolve())
        else:
            dest = ws / target
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(_OKF_POINTER + "\n", encoding="utf-8")
            created.append(dest.resolve())
    return created


def _missing_artifact_message(task_id: str, strategy: ContextStrategy) -> str:
    return f"task {task_id}: context artifact missing for strategy {strategy.value}"
