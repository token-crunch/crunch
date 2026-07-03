"""Tests for task manifest loading and validation."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from typer.testing import CliRunner

from crunch.cli import app
from crunch.errors import TaskValidationError
from crunch.models import RunLimits
from crunch.taskspec import (
    ContextArtifacts,
    EnvironmentRef,
    RepoRef,
    VerifierSpec,
    load_task,
    manifest_hash,
    validate_task_dir,
)

FIXTURES = Path(__file__).parent / "fixtures" / "tasks"
VALID = FIXTURES / "valid-minimal"
runner = CliRunner()


def test_load_valid_task() -> None:
    task = load_task(VALID)
    assert task.task_id == "valid-minimal"
    assert task.title == "Minimal valid task"
    assert task.task_dir == VALID.resolve()
    assert task.repo == RepoRef(
        git_url=None,
        commit=None,
        tarball=VALID.resolve() / "repo.tar.gz",
        tarball_sha256=hashlib.sha256((VALID / "repo.tar.gz").read_bytes()).hexdigest(),
    )
    assert task.prompt_file == VALID.resolve() / "prompt.md"
    assert task.environment == EnvironmentRef(
        dockerfile=VALID.resolve() / "environment" / "Dockerfile",
        image=None,
    )
    assert task.verifier == VerifierSpec(
        entrypoint=VALID.resolve() / "verifier" / "verify.sh",
        timeout_seconds=300,
        partial_credit=False,
    )
    assert task.limits == RunLimits(
        wall_clock_seconds=300,
        max_turns=5,
        budget_usd=0.10,
    )
    assert task.context == ContextArtifacts(
        agents_md=None,
        skills_dir=None,
        okf_dir=None,
    )
    assert task.tags == ("test",)
    assert manifest_hash(VALID) == hashlib.sha256((VALID / "task.yaml").read_bytes()).hexdigest()


def test_both_repo_forms_rejected() -> None:
    errors = validate_task_dir(FIXTURES / "both-repo-forms")
    assert any("repo" in error for error in errors)


def test_path_escape_rejected() -> None:
    errors = validate_task_dir(FIXTURES / "path-escape")
    assert any(".." in error for error in errors)


def test_task_id_mismatch_rejected() -> None:
    errors = validate_task_dir(FIXTURES / "task-id-mismatch")
    assert any("does not match directory name" in error for error in errors)


def test_tarball_with_verifier_dir_rejected() -> None:
    errors = validate_task_dir(FIXTURES / "tarball-with-verifier")
    assert any("SPEC §5.3" in error for error in errors)


def test_cli_validate_exit_codes() -> None:
    valid = runner.invoke(app, ["task", "validate", str(VALID)])
    assert valid.exit_code == 0

    broken = runner.invoke(app, ["task", "validate", str(FIXTURES / "both-repo-forms")])
    assert broken.exit_code == 3
    assert broken.output.strip()


def test_load_task_raises_task_validation_error() -> None:
    with pytest.raises(TaskValidationError) as exc_info:
        load_task(FIXTURES / "both-repo-forms")
    assert exc_info.value.errors
