"""Task manifest loading and validation."""

from __future__ import annotations

import hashlib
import re
import tarfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import yaml

from crunch.errors import TaskValidationError
from crunch.models import RunLimits

_TASK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")


@dataclass(frozen=True, slots=True)
class RepoRef:
    git_url: str | None
    commit: str | None
    tarball: Path | None
    tarball_sha256: str | None


@dataclass(frozen=True, slots=True)
class EnvironmentRef:
    dockerfile: Path | None
    image: str | None


@dataclass(frozen=True, slots=True)
class VerifierSpec:
    entrypoint: Path
    timeout_seconds: int
    partial_credit: bool


@dataclass(frozen=True, slots=True)
class ContextArtifacts:
    agents_md: Path | None
    skills_dir: Path | None
    okf_dir: Path | None


@dataclass(frozen=True, slots=True)
class Task:
    task_id: str
    title: str
    task_dir: Path
    repo: RepoRef
    prompt_file: Path
    environment: EnvironmentRef
    verifier: VerifierSpec
    limits: RunLimits
    context: ContextArtifacts
    tags: tuple[str, ...]


def manifest_hash(task_dir: Path) -> str:
    """Return sha256 hex digest of task.yaml bytes."""
    manifest_path = task_dir / "task.yaml"
    return hashlib.sha256(manifest_path.read_bytes()).hexdigest()


def load_task(task_dir: Path) -> Task:
    """Load and validate a task directory; raise TaskValidationError on failure."""
    errors = validate_task_dir(task_dir)
    if errors:
        raise TaskValidationError(errors)
    return _build_task(task_dir, _load_manifest(task_dir))


def validate_task_dir(task_dir: Path) -> list[str]:
    """Validate a task directory; return one message per problem."""
    errors: list[str] = []
    manifest_path = task_dir / "task.yaml"
    if not manifest_path.is_file():
        return ["task.yaml is missing"]

    try:
        manifest = _load_manifest(task_dir)
    except yaml.YAMLError as exc:
        return [f"task.yaml is not valid YAML: {exc}"]

    _validate_schema_version(manifest, errors)
    _validate_task_id(manifest, task_dir, errors)
    _validate_title(manifest, errors)
    repo = _validate_repo(manifest, task_dir, errors)
    prompt_file = _validate_prompt_file(manifest, task_dir, errors)
    environment = _validate_environment(manifest, task_dir, errors)
    verifier = _validate_verifier(manifest, task_dir, errors)
    limits = _validate_limits(manifest, errors)
    context = _validate_context(manifest, task_dir, errors)
    _validate_tags(manifest, errors)

    if repo is not None and repo.tarball is not None:
        _validate_tarball_secrecy(repo.tarball, errors)

    _ = (prompt_file, environment, verifier, limits, context)
    return errors


def _load_manifest(task_dir: Path) -> dict[str, Any]:
    manifest_path = task_dir / "task.yaml"
    loaded = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        msg = "task.yaml must contain a mapping at the top level"
        raise TaskValidationError([msg])
    return cast(dict[str, Any], loaded)


def _require_mapping(raw: object, field: str, errors: list[str]) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        errors.append(f"{field} must be a mapping")
        return None
    return cast(dict[str, Any], raw)


def _build_task(task_dir: Path, manifest: dict[str, Any]) -> Task:
    task_dir = task_dir.resolve()
    repo_data = cast(dict[str, Any], manifest["repo"])
    env_data = cast(dict[str, Any], manifest["environment"])
    verifier_data = cast(dict[str, Any], manifest["verifier"])
    limits_data = cast(dict[str, Any], manifest["limits"])
    context_raw: object = manifest.get("context") or {}
    context_data = cast(dict[str, Any], context_raw) if isinstance(context_raw, dict) else {}

    repo = RepoRef(
        git_url=repo_data.get("git_url"),
        commit=repo_data.get("commit"),
        tarball=_resolve_path(task_dir, str(repo_data["tarball"]))
        if repo_data.get("tarball")
        else None,
        tarball_sha256=repo_data.get("tarball_sha256"),
    )
    environment = EnvironmentRef(
        dockerfile=_resolve_path(task_dir, str(env_data["dockerfile"]))
        if env_data.get("dockerfile")
        else None,
        image=env_data.get("image"),
    )
    verifier = VerifierSpec(
        entrypoint=_resolve_path(task_dir, str(verifier_data["entrypoint"])),
        timeout_seconds=int(verifier_data["timeout_seconds"]),
        partial_credit=bool(verifier_data["partial_credit"]),
    )
    limits = RunLimits(
        wall_clock_seconds=int(limits_data["wall_clock_seconds"]),
        max_turns=int(limits_data["max_turns"]),
        budget_usd=float(limits_data["budget_usd"]),
    )
    context = ContextArtifacts(
        agents_md=_resolve_path(task_dir, str(context_data["agents_md"]))
        if context_data.get("agents_md")
        else None,
        skills_dir=_resolve_path(task_dir, str(context_data["skills_dir"]))
        if context_data.get("skills_dir")
        else None,
        okf_dir=_resolve_path(task_dir, str(context_data["okf_dir"]))
        if context_data.get("okf_dir")
        else None,
    )
    tags_raw: object = manifest.get("tags") or []
    tags = tuple(str(tag) for tag in cast(list[object], tags_raw))

    return Task(
        task_id=str(manifest["task_id"]),
        title=str(manifest["title"]),
        task_dir=task_dir,
        repo=repo,
        prompt_file=_resolve_path(task_dir, str(manifest["prompt_file"])),
        environment=environment,
        verifier=verifier,
        limits=limits,
        context=context,
        tags=tags,
    )


def _validate_schema_version(manifest: Mapping[str, Any], errors: list[str]) -> None:
    version = manifest.get("schema_version")
    if version != 1:
        errors.append(f"schema_version must be 1, got {version!r}")


def _validate_task_id(manifest: Mapping[str, Any], task_dir: Path, errors: list[str]) -> None:
    task_id = manifest.get("task_id")
    if not isinstance(task_id, str):
        errors.append("task_id must be a string")
        return
    if not _TASK_ID_RE.match(task_id):
        errors.append(f"task_id {task_id!r} must match ^[a-z0-9][a-z0-9-]{{1,63}}$")
    if task_id != task_dir.name:
        errors.append(f"task_id {task_id!r} does not match directory name {task_dir.name!r}")


def _validate_title(manifest: Mapping[str, Any], errors: list[str]) -> None:
    title = manifest.get("title")
    if not isinstance(title, str) or not title:
        errors.append("title must be a non-empty string")


def _validate_repo(
    manifest: Mapping[str, Any], task_dir: Path, errors: list[str]
) -> RepoRef | None:
    repo = _require_mapping(manifest.get("repo"), "repo", errors)
    if repo is None:
        return None

    has_git = bool(repo.get("git_url")) or bool(repo.get("commit"))
    has_tarball = bool(repo.get("tarball")) or bool(repo.get("tarball_sha256"))

    if has_git and has_tarball:
        errors.append("repo must specify exactly one of git_url+commit or tarball+tarball_sha256")
        return None
    if not has_git and not has_tarball:
        errors.append("repo must specify exactly one of git_url+commit or tarball+tarball_sha256")
        return None

    if has_git:
        git_url = repo.get("git_url")
        commit = repo.get("commit")
        if not isinstance(git_url, str) or not git_url:
            errors.append("repo.git_url must be a non-empty string")
        if not isinstance(commit, str) or not _COMMIT_RE.match(commit):
            errors.append("repo.commit must be a 40-character lowercase hex SHA")
        return RepoRef(
            git_url=git_url if isinstance(git_url, str) else None,
            commit=commit if isinstance(commit, str) else None,
            tarball=None,
            tarball_sha256=None,
        )

    tarball_raw = repo.get("tarball")
    tarball_sha256 = repo.get("tarball_sha256")
    if not isinstance(tarball_raw, str):
        errors.append("repo.tarball must be a string path")
        return None
    if not isinstance(tarball_sha256, str) or not tarball_sha256:
        errors.append("repo.tarball_sha256 must be a non-empty string")

    tarball_path = _validate_relative_path(
        tarball_raw, task_dir, "repo.tarball", errors, must_exist=True
    )
    return RepoRef(
        git_url=None,
        commit=None,
        tarball=tarball_path,
        tarball_sha256=tarball_sha256,
    )


def _validate_prompt_file(
    manifest: Mapping[str, Any], task_dir: Path, errors: list[str]
) -> Path | None:
    prompt_file = manifest.get("prompt_file")
    if not isinstance(prompt_file, str):
        errors.append("prompt_file must be a string path")
        return None
    return _validate_relative_path(prompt_file, task_dir, "prompt_file", errors, must_exist=True)


def _validate_environment(
    manifest: Mapping[str, Any], task_dir: Path, errors: list[str]
) -> EnvironmentRef | None:
    environment = _require_mapping(manifest.get("environment"), "environment", errors)
    if environment is None:
        return None

    has_dockerfile = bool(environment.get("dockerfile"))
    has_image = bool(environment.get("image"))
    if has_dockerfile and has_image:
        errors.append("environment must specify exactly one of dockerfile or image")
        return None
    if not has_dockerfile and not has_image:
        errors.append("environment must specify exactly one of dockerfile or image")
        return None

    if has_dockerfile:
        dockerfile_raw = environment.get("dockerfile")
        if not isinstance(dockerfile_raw, str):
            errors.append("environment.dockerfile must be a string path")
            return None
        dockerfile = _validate_relative_path(
            dockerfile_raw, task_dir, "environment.dockerfile", errors, must_exist=True
        )
        return EnvironmentRef(dockerfile=dockerfile, image=None)

    image = environment.get("image")
    if not isinstance(image, str) or not image:
        errors.append("environment.image must be a non-empty string")
        return None
    return EnvironmentRef(dockerfile=None, image=image)


def _validate_verifier(
    manifest: Mapping[str, Any], task_dir: Path, errors: list[str]
) -> VerifierSpec | None:
    verifier = _require_mapping(manifest.get("verifier"), "verifier", errors)
    if verifier is None:
        return None

    entrypoint_raw = verifier.get("entrypoint")
    if not isinstance(entrypoint_raw, str):
        errors.append("verifier.entrypoint must be a string path")
        return None
    entrypoint = _validate_relative_path(
        entrypoint_raw, task_dir, "verifier.entrypoint", errors, must_exist=True
    )

    timeout_seconds = verifier.get("timeout_seconds")
    if not isinstance(timeout_seconds, int) or timeout_seconds <= 0:
        errors.append("verifier.timeout_seconds must be a positive integer")

    partial_credit = verifier.get("partial_credit")
    if not isinstance(partial_credit, bool):
        errors.append("verifier.partial_credit must be a boolean")

    if entrypoint is None:
        return None
    return VerifierSpec(
        entrypoint=entrypoint,
        timeout_seconds=int(timeout_seconds) if isinstance(timeout_seconds, int) else 0,
        partial_credit=bool(partial_credit) if isinstance(partial_credit, bool) else False,
    )


def _validate_limits(manifest: Mapping[str, Any], errors: list[str]) -> RunLimits | None:
    limits = _require_mapping(manifest.get("limits"), "limits", errors)
    if limits is None:
        return None

    wall_clock_seconds = limits.get("wall_clock_seconds")
    max_turns = limits.get("max_turns")
    budget_usd = limits.get("budget_usd")

    if not isinstance(wall_clock_seconds, int) or wall_clock_seconds <= 0:
        errors.append("limits.wall_clock_seconds must be a positive integer")
    if not isinstance(max_turns, int) or max_turns <= 0:
        errors.append("limits.max_turns must be a positive integer")
    if not isinstance(budget_usd, (int, float)) or budget_usd <= 0:
        errors.append("limits.budget_usd must be a positive number")

    if (
        isinstance(wall_clock_seconds, int)
        and isinstance(max_turns, int)
        and isinstance(budget_usd, (int, float))
        and wall_clock_seconds > 0
        and max_turns > 0
        and budget_usd > 0
    ):
        return RunLimits(
            wall_clock_seconds=wall_clock_seconds,
            max_turns=max_turns,
            budget_usd=float(budget_usd),
        )
    return None


def _validate_context(
    manifest: Mapping[str, Any], task_dir: Path, errors: list[str]
) -> ContextArtifacts | None:
    context = manifest.get("context")
    if context is None:
        return ContextArtifacts(agents_md=None, skills_dir=None, okf_dir=None)
    context_map = _require_mapping(context, "context", errors)
    if context_map is None:
        return None

    agents_md = None
    skills_dir = None
    okf_dir = None

    if "agents_md" in context_map:
        raw = context_map["agents_md"]
        if not isinstance(raw, str):
            errors.append("context.agents_md must be a string path")
        else:
            agents_md = _validate_relative_path(
                raw, task_dir, "context.agents_md", errors, must_exist=True
            )

    if "skills_dir" in context_map:
        raw = context_map["skills_dir"]
        if not isinstance(raw, str):
            errors.append("context.skills_dir must be a string path")
        else:
            skills_dir = _validate_relative_path(
                raw, task_dir, "context.skills_dir", errors, must_exist=True
            )

    if "okf_dir" in context_map:
        raw = context_map["okf_dir"]
        if not isinstance(raw, str):
            errors.append("context.okf_dir must be a string path")
        else:
            okf_dir = _validate_relative_path(
                raw, task_dir, "context.okf_dir", errors, must_exist=True
            )

    return ContextArtifacts(agents_md=agents_md, skills_dir=skills_dir, okf_dir=okf_dir)


def _validate_tags(manifest: Mapping[str, Any], errors: list[str]) -> None:
    tags = manifest.get("tags")
    if tags is None:
        return
    if not isinstance(tags, list):
        errors.append("tags must be a list of strings")
        return
    for index, tag in enumerate(cast(list[object], tags)):
        if not isinstance(tag, str):
            errors.append(f"tags[{index}] must be a string")


def _validate_tarball_secrecy(tarball: Path, errors: list[str]) -> None:
    try:
        with tarfile.open(tarball, "r:*") as archive:
            for member in archive.getmembers():
                name = member.name.lstrip("./")
                top = name.split("/", 1)[0]
                if top == "verifier":
                    errors.append(
                        "repo tarball must not contain a top-level verifier/ entry (SPEC §5.3)"
                    )
                    return
    except tarfile.TarError as exc:
        errors.append(f"repo tarball is not a valid tar archive: {exc}")


def _validate_relative_path(
    raw: str,
    task_dir: Path,
    field: str,
    errors: list[str],
    *,
    must_exist: bool,
) -> Path | None:
    path = Path(raw)
    if path.is_absolute():
        errors.append(f"{field} must be a relative path inside the task directory")
        return None
    if ".." in path.parts:
        errors.append(f"{field} must not contain '..'")
        return None

    resolved = _safe_resolve(task_dir, path)
    if resolved is None:
        errors.append(f"{field} resolves outside the task directory")
        return None
    if must_exist and not resolved.exists():
        errors.append(f"{field} does not exist: {raw}")
        return None
    return resolved


def _safe_resolve(task_dir: Path, relative: Path) -> Path | None:
    task_root = task_dir.resolve()
    candidate = (task_root / relative).resolve()
    try:
        candidate.relative_to(task_root)
    except ValueError:
        return None

    for parent in [candidate, *candidate.parents]:
        if parent == task_root:
            break
        if parent.is_symlink():
            link_target = parent.resolve()
            try:
                link_target.relative_to(task_root)
            except ValueError:
                return None
    return candidate


def _resolve_path(task_dir: Path, relative: str) -> Path:
    return (task_dir.resolve() / relative).resolve()
