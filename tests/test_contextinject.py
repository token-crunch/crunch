"""Tests for context-strategy artifact injection."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

import pytest

from crunch.agents.base import load_agent_config
from crunch.agents.registry import get_adapter
from crunch.contextinject import inject_context
from crunch.errors import TaskValidationError
from crunch.models import ContextStrategy, RunLimits
from crunch.taskspec import (
    ContextArtifacts,
    EnvironmentRef,
    RepoRef,
    Task,
    VerifierSpec,
)
from crunch.workspace import compute_diff, materialize_workspace

FIXTURES = Path(__file__).parent / "fixtures" / "tasks"
VALID = FIXTURES / "valid-minimal"
ECHO_CONFIG = Path("configs/agents/echo.yaml")


def _base_task(task_dir: Path, context: ContextArtifacts) -> Task:
    return Task(
        task_id=task_dir.name,
        title="Inject test task",
        task_dir=task_dir,
        repo=RepoRef(
            git_url=None,
            commit=None,
            tarball=VALID.resolve() / "repo.tar.gz",
            tarball_sha256=hashlib.sha256((VALID / "repo.tar.gz").read_bytes()).hexdigest(),
        ),
        prompt_file=task_dir / "prompt.md",
        environment=EnvironmentRef(dockerfile=None, image="alpine:3.20"),
        verifier=VerifierSpec(
            entrypoint=task_dir / "verifier" / "verify.sh",
            timeout_seconds=300,
            partial_credit=False,
        ),
        limits=RunLimits(wall_clock_seconds=300, max_turns=5, budget_usd=0.10),
        context=context,
        tags=(),
    )


def _workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "workspace"
    materialize_workspace(
        _base_task(tmp_path / "task", ContextArtifacts(None, None, None)),
        ws,
        tmp_path / "git-cache",
    )
    return ws


def _adapter() -> object:
    return get_adapter(load_agent_config(ECHO_CONFIG))


def test_none_injects_nothing(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    before = hashlib.sha256(ws.read_bytes() if ws.is_file() else b"").hexdigest()
    tree_before = _tree_digest(ws)

    created = inject_context(
        _base_task(tmp_path / "task", ContextArtifacts(None, None, None)),
        ContextStrategy.NONE,
        ws,
        _adapter(),  # type: ignore[arg-type]
    )

    assert created == ()
    assert _tree_digest(ws) == tree_before
    del before


def _tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_file():
            digest.update(str(path.relative_to(root)).encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


def test_agents_md_content_and_commit(tmp_path: Path) -> None:
    task_dir = tmp_path / "agents-task"
    task_dir.mkdir()
    context_dir = task_dir / "context"
    context_dir.mkdir()
    agents_md = context_dir / "AGENTS.md"
    agents_md.write_text("# Agent rules\nBe helpful.\n", encoding="utf-8")
    (task_dir / "verifier").mkdir()
    (task_dir / "verifier" / "verify.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (task_dir / "prompt.md").write_text("prompt\n", encoding="utf-8")

    task = _base_task(task_dir, ContextArtifacts(agents_md=agents_md, skills_dir=None, okf_dir=None))
    ws = _workspace(tmp_path)

    created = inject_context(task, ContextStrategy.AGENTS_MD, ws, _adapter())  # type: ignore[arg-type]

    dest = ws / "AGENTS.md"
    assert created == (dest.resolve(),)
    assert dest.read_text(encoding="utf-8") == agents_md.read_text(encoding="utf-8")
    assert compute_diff(ws) == ""


def test_skills_tree_copied(tmp_path: Path) -> None:
    task_dir = tmp_path / "skills-task"
    task_dir.mkdir()
    skills_src = task_dir / "context" / "skills"
    nested = skills_src / "lint" / "rules"
    nested.mkdir(parents=True)
    skill_file = nested / "rule.md"
    payload = b"nested skill bytes\xff"
    skill_file.write_bytes(payload)
    (task_dir / "verifier").mkdir()
    (task_dir / "verifier" / "verify.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (task_dir / "prompt.md").write_text("prompt\n", encoding="utf-8")

    task = _base_task(
        task_dir,
        ContextArtifacts(agents_md=None, skills_dir=skills_src, okf_dir=None),
    )
    ws = _workspace(tmp_path)

    created = inject_context(task, ContextStrategy.SKILLS, ws, _adapter())  # type: ignore[arg-type]

    dest_root = ws / ".agents" / "skills"
    assert created == (dest_root.resolve(),)
    copied = dest_root / "lint" / "rules" / "rule.md"
    assert copied.read_bytes() == payload
    assert compute_diff(ws) == ""


def test_okf_pointer_generated(tmp_path: Path) -> None:
    task_dir = tmp_path / "okf-task"
    task_dir.mkdir()
    okf_src = task_dir / "context" / "okf"
    okf_src.mkdir()
    (okf_src / "bundle.json").write_text('{"version": 1}\n', encoding="utf-8")
    (task_dir / "verifier").mkdir()
    (task_dir / "verifier" / "verify.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (task_dir / "prompt.md").write_text("prompt\n", encoding="utf-8")

    task = _base_task(
        task_dir,
        ContextArtifacts(agents_md=None, skills_dir=None, okf_dir=okf_src),
    )
    ws = _workspace(tmp_path)

    created = inject_context(task, ContextStrategy.OKF, ws, _adapter())  # type: ignore[arg-type]

    okf_dest = ws / "okf"
    agents_dest = ws / "AGENTS.md"
    assert okf_dest.is_dir()
    assert (okf_dest / "bundle.json").read_text(encoding="utf-8") == '{"version": 1}\n'
    assert "okf/" in agents_dest.read_text(encoding="utf-8")
    assert agents_dest.resolve() in created
    assert okf_dest.resolve() in created
    assert compute_diff(ws) == ""


def test_missing_artifact_raises(tmp_path: Path) -> None:
    task_dir = tmp_path / "missing-skills"
    task_dir.mkdir()
    (task_dir / "verifier").mkdir()
    (task_dir / "verifier" / "verify.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (task_dir / "prompt.md").write_text("prompt\n", encoding="utf-8")

    task = _base_task(
        task_dir,
        ContextArtifacts(agents_md=None, skills_dir=None, okf_dir=None),
    )
    ws = _workspace(tmp_path)

    with pytest.raises(TaskValidationError) as exc_info:
        inject_context(task, ContextStrategy.SKILLS, ws, _adapter())  # type: ignore[arg-type]

    message = str(exc_info.value)
    assert task.task_id in message
    assert ContextStrategy.SKILLS.value in message
