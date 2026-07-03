"""Workspace materialization, diffing, and archiving."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import tarfile
from pathlib import Path

from crunch.errors import TaskValidationError, WorkspaceError
from crunch.taskspec import Task

_MIRROR_MARKER = ".crunch-mirror-initialized"


def materialize_workspace(task: Task, dest: Path, git_cache_dir: Path) -> None:
    """Materialize a task repo into dest as a clean git workspace."""
    if dest.exists():
        shutil.rmtree(dest)

    repo = task.repo
    if repo.git_url is not None and repo.commit is not None:
        _materialize_git(repo.git_url, repo.commit, dest, git_cache_dir)
    elif repo.tarball is not None and repo.tarball_sha256 is not None:
        _materialize_tarball(repo.tarball, repo.tarball_sha256, dest)
    else:
        raise TaskValidationError(["repo must specify git_url+commit or tarball+tarball_sha256"])

    _assert_clean(dest)


def commit_all(workspace: Path, message: str) -> None:
    """Stage all changes and commit, allowing empty commits."""
    _run_git(["add", "-A"], cwd=workspace)
    _run_git(["commit", "--allow-empty", "-m", message], cwd=workspace)


def compute_diff(workspace: Path) -> str:
    """Return unified diff including untracked files via intent-to-add."""
    _run_git(["add", "-AN"], cwd=workspace)
    return _run_git(["diff", "HEAD"], cwd=workspace)


def archive_workspace(workspace: Path, dest_tar_gz: Path) -> None:
    """Snapshot the workspace tree, including .git, as a gzip tar archive."""
    dest_tar_gz.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(dest_tar_gz, "w:gz") as archive:
        archive.add(workspace, arcname=".")


def _cache_dir_name(git_url: str) -> str:
    digest = hashlib.sha256(git_url.encode()).hexdigest()
    return f"repo-{digest[:16]}"


def _materialize_git(git_url: str, commit: str, dest: Path, git_cache_dir: Path) -> None:
    cache_path = _ensure_mirror_cache(git_url, git_cache_dir)
    _run_git(["clone", "--no-checkout", str(cache_path), str(dest)])
    _configure_identity(dest)
    _run_git(["checkout", commit], cwd=dest)


def _ensure_mirror_cache(git_url: str, git_cache_dir: Path) -> Path:
    git_cache_dir.mkdir(parents=True, exist_ok=True)
    cache_path = git_cache_dir / _cache_dir_name(git_url)
    marker = cache_path / _MIRROR_MARKER
    if not cache_path.exists():
        _run_git(["clone", "--mirror", git_url, str(cache_path)])
        marker.touch()
    else:
        _run_git(["fetch", "--prune"], cwd=cache_path)
    return cache_path


def _materialize_tarball(tarball: Path, expected_sha256: str, dest: Path) -> None:
    digest = hashlib.sha256(tarball.read_bytes()).hexdigest()
    if digest != expected_sha256:
        raise TaskValidationError(
            [f"tarball sha256 mismatch: expected {expected_sha256}, got {digest}"]
        )

    dest.mkdir(parents=True)
    with tarfile.open(tarball, "r:*") as archive:
        _safe_extract(archive, dest)

    _run_git(["init"], cwd=dest)
    _configure_identity(dest)
    _run_git(["add", "-A"], cwd=dest)
    _run_git(["commit", "-m", "crunch: base"], cwd=dest)


def _safe_extract(archive: tarfile.TarFile, dest: Path) -> None:
    dest_root = dest.resolve()
    members: list[tarfile.TarInfo] = []
    for member in archive.getmembers():
        member_path = Path(member.name)
        if member_path.is_absolute() or ".." in member_path.parts:
            raise WorkspaceError(f"unsafe tar member: {member.name}")
        target = (dest_root / member.name).resolve()
        try:
            target.relative_to(dest_root)
        except ValueError:
            raise WorkspaceError(f"unsafe tar member: {member.name}") from None
        members.append(member)
    archive.extractall(dest_root, members=members, filter="data")


def _configure_identity(workspace: Path) -> None:
    _run_git(["config", "user.email", "crunch@localhost"], cwd=workspace)
    _run_git(["config", "user.name", "crunch"], cwd=workspace)


def _assert_clean(workspace: Path) -> None:
    status = _run_git(["status", "--porcelain"], cwd=workspace)
    if status.strip():
        raise WorkspaceError(f"workspace not clean after materialize: {status.strip()}")


def _run_git(args: list[str], *, cwd: Path | None = None) -> str:
    result = subprocess.run(  # noqa: S603  # git on PATH; argv from task config, shell=False
        ["git", *args],  # noqa: S607  # git resolved from PATH; shell=False only
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        stderr = result.stderr.strip() or result.stdout.strip()
        raise WorkspaceError(f"git {' '.join(args)} failed: {stderr}")
    return result.stdout
