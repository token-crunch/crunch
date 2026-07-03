"""Tests for workspace materialization, diffing, and archiving."""

from __future__ import annotations

import hashlib
import io
import subprocess
import tarfile
from pathlib import Path

import pytest

from crunch.errors import TaskValidationError, WorkspaceError
from crunch.models import RunLimits
from crunch.taskspec import (
    ContextArtifacts,
    EnvironmentRef,
    RepoRef,
    Task,
    VerifierSpec,
    load_task,
)
from crunch.workspace import compute_diff, materialize_workspace

FIXTURES = Path(__file__).parent / "fixtures" / "tasks"
VALID = FIXTURES / "valid-minimal"
_MIRROR_MARKER = ".crunch-mirror-initialized"


def _run_git(args: list[str], *, cwd: Path | None = None) -> str:
    result = subprocess.run(  # noqa: S603  # git on PATH; argv from test helpers, shell=False
        ["git", *args],  # noqa: S607  # git resolved from PATH; shell=False only
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _init_bare_repo(tmp_path: Path) -> tuple[str, str]:
    bare = tmp_path / "repo.git"
    work = tmp_path / "work"
    work.mkdir()
    (work / "README.md").write_text("pinned\n", encoding="utf-8")
    _run_git(["init"], cwd=work)
    _run_git(["config", "user.email", "test@example.com"], cwd=work)
    _run_git(["config", "user.name", "test"], cwd=work)
    _run_git(["add", "README.md"], cwd=work)
    _run_git(["commit", "-m", "pinned"], cwd=work)
    pinned = _run_git(["rev-parse", "HEAD"], cwd=work)
    _run_git(["clone", "--bare", str(work), str(bare)])
    return bare.as_uri(), pinned


def _push_newer_commit(git_url: str, tmp_path: Path) -> None:
    work = tmp_path / "work-newer"
    _run_git(["clone", git_url, str(work)])
    _run_git(["config", "user.email", "test@example.com"], cwd=work)
    _run_git(["config", "user.name", "test"], cwd=work)
    (work / "README.md").write_text("newer\n", encoding="utf-8")
    _run_git(["commit", "-am", "newer"], cwd=work)
    _run_git(["push", "origin", "HEAD"], cwd=work)


def _git_task(tmp_path: Path, git_url: str, commit: str) -> Task:
    task_dir = tmp_path / "git-task"
    task_dir.mkdir()
    return Task(
        task_id="git-task",
        title="Git task",
        task_dir=task_dir,
        repo=RepoRef(
            git_url=git_url,
            commit=commit,
            tarball=None,
            tarball_sha256=None,
        ),
        prompt_file=task_dir / "prompt.md",
        environment=EnvironmentRef(dockerfile=None, image="alpine:3.20"),
        verifier=VerifierSpec(
            entrypoint=task_dir / "verifier" / "verify.sh",
            timeout_seconds=300,
            partial_credit=False,
        ),
        limits=RunLimits(wall_clock_seconds=300, max_turns=5, budget_usd=0.10),
        context=ContextArtifacts(agents_md=None, skills_dir=None, okf_dir=None),
        tags=(),
    )


def _write_escape_tarball(path: Path) -> None:
    payload = b"evil"
    info = tarfile.TarInfo(name="../evil")
    info.size = len(payload)
    with tarfile.open(path, "w:gz") as archive:
        archive.addfile(info, io.BytesIO(payload))


def test_materialize_git_pinned_commit(tmp_path: Path) -> None:
    git_url, pinned = _init_bare_repo(tmp_path)
    task = _git_task(tmp_path, git_url, pinned)
    cache = tmp_path / "cache"
    dest1 = tmp_path / "workspace1"

    materialize_workspace(task, dest1, cache)
    assert _run_git(["rev-parse", "HEAD"], cwd=dest1) == pinned
    assert (dest1 / "README.md").read_text(encoding="utf-8") == "pinned\n"

    cache_name = f"repo-{hashlib.sha256(git_url.encode()).hexdigest()[:16]}"
    marker = cache / cache_name / _MIRROR_MARKER
    assert marker.is_file()
    marker_mtime = marker.stat().st_mtime_ns

    _push_newer_commit(git_url, tmp_path)

    dest2 = tmp_path / "workspace2"
    materialize_workspace(task, dest2, cache)
    assert _run_git(["rev-parse", "HEAD"], cwd=dest2) == pinned
    assert (dest2 / "README.md").read_text(encoding="utf-8") == "pinned\n"
    assert marker.stat().st_mtime_ns == marker_mtime


def test_materialize_tarball_and_diff(tmp_path: Path) -> None:
    task = load_task(VALID)
    dest = tmp_path / "workspace"
    materialize_workspace(task, dest, tmp_path / "cache")

    assert compute_diff(dest) == ""

    readme = dest / "README.md"
    readme.write_text("edited\n", encoding="utf-8")
    (dest / "new.txt").write_text("added\n", encoding="utf-8")
    diff = compute_diff(dest)

    assert "README.md" in diff
    assert "new.txt" in diff
    assert "edited" in diff
    assert "added" in diff


def test_tarball_hash_mismatch(tmp_path: Path) -> None:
    task = load_task(VALID)
    bad_task = Task(
        task_id=task.task_id,
        title=task.title,
        task_dir=task.task_dir,
        repo=RepoRef(
            git_url=None,
            commit=None,
            tarball=task.repo.tarball,
            tarball_sha256="0" * 64,
        ),
        prompt_file=task.prompt_file,
        environment=task.environment,
        verifier=task.verifier,
        limits=task.limits,
        context=task.context,
        tags=task.tags,
    )

    with pytest.raises(TaskValidationError, match="sha256 mismatch"):
        materialize_workspace(bad_task, tmp_path / "workspace", tmp_path / "cache")


def test_tarball_member_escape_rejected(tmp_path: Path) -> None:
    tarball = tmp_path / "evil.tar.gz"
    _write_escape_tarball(tarball)
    digest = hashlib.sha256(tarball.read_bytes()).hexdigest()
    task = _git_task(tmp_path, "unused", "0" * 40)
    task = Task(
        task_id=task.task_id,
        title=task.title,
        task_dir=task.task_dir,
        repo=RepoRef(
            git_url=None,
            commit=None,
            tarball=tarball,
            tarball_sha256=digest,
        ),
        prompt_file=task.prompt_file,
        environment=task.environment,
        verifier=task.verifier,
        limits=task.limits,
        context=task.context,
        tags=task.tags,
    )

    with pytest.raises(WorkspaceError, match="unsafe tar member"):
        materialize_workspace(task, tmp_path / "workspace", tmp_path / "cache")


def test_missing_commit_fails(tmp_path: Path) -> None:
    git_url, _pinned = _init_bare_repo(tmp_path)
    missing = "0" * 40
    task = _git_task(tmp_path, git_url, missing)

    with pytest.raises(WorkspaceError, match="checkout"):
        materialize_workspace(task, tmp_path / "workspace", tmp_path / "cache")
