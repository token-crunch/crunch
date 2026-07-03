"""Global harness configuration loader."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from crunch.errors import ConfigError

_TOP_LEVEL_KEYS = frozenset({"schema_version", "paths", "docker", "retry", "artifacts"})
_PATHS_KEYS = frozenset(
    {"waves_dir", "runs_dir", "db_path", "git_cache_dir", "agents_dir", "pricing_file"}
)
_DOCKER_KEYS = frozenset({"binary", "memory", "cpus", "pids_limit"})
_RETRY_KEYS = frozenset({"max_infra_retries", "backoff_seconds"})
_ARTIFACTS_KEYS = frozenset({"keep_workspace_tarball"})
_REQUIRED_PATHS_KEYS = frozenset({"waves_dir", "runs_dir", "db_path", "git_cache_dir"})


@dataclass(frozen=True, slots=True)
class HarnessConfig:
    waves_dir: Path
    runs_dir: Path
    db_path: Path
    git_cache_dir: Path
    agents_dir: Path
    pricing_file: Path
    docker_binary: str
    docker_memory: str
    docker_cpus: float
    docker_pids_limit: int
    max_infra_retries: int
    backoff_seconds: int
    keep_workspace_tarball: bool


def _reject_unknown_keys(data: dict[str, Any], allowed: frozenset[str], context: str) -> None:
    for key in data:
        if key not in allowed:
            label = f"{context}.{key}" if context else key
            raise ConfigError(f"unknown key {label}")


def _require_table(raw: object, name: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        if name == "paths":
            raise ConfigError("missing required section [paths]")
        raise ConfigError(f"[{name}] must be a table")
    return cast(dict[str, Any], raw)


def _parse_paths(paths_raw: dict[str, Any]) -> dict[str, Path]:
    _reject_unknown_keys(paths_raw, _PATHS_KEYS, "paths")
    missing = _REQUIRED_PATHS_KEYS - paths_raw.keys()
    if missing:
        raise ConfigError(f"missing required [paths] key: {sorted(missing)[0]}")

    paths = {key: Path(str(paths_raw[key])).expanduser() for key in _PATHS_KEYS if key in paths_raw}
    if "agents_dir" not in paths:
        paths["agents_dir"] = Path("configs/agents").expanduser()
    if "pricing_file" not in paths:
        paths["pricing_file"] = Path("configs/pricing.yaml").expanduser()
    return paths


def _parse_docker(docker_raw: object) -> tuple[str, str, float, int]:
    table = _require_table(docker_raw, "docker")
    _reject_unknown_keys(table, _DOCKER_KEYS, "docker")
    return (
        str(table.get("binary", "docker")),
        str(table.get("memory", "8g")),
        float(table.get("cpus", 4.0)),
        int(table.get("pids_limit", 4096)),
    )


def _parse_retry(retry_raw: object) -> tuple[int, int]:
    table = _require_table(retry_raw, "retry")
    _reject_unknown_keys(table, _RETRY_KEYS, "retry")
    return int(table.get("max_infra_retries", 2)), int(table.get("backoff_seconds", 30))


def _parse_artifacts(artifacts_raw: object) -> bool:
    table = _require_table(artifacts_raw, "artifacts")
    _reject_unknown_keys(table, _ARTIFACTS_KEYS, "artifacts")
    return bool(table.get("keep_workspace_tarball", True))


def load_config(path: Path) -> HarnessConfig:
    """Load and validate harness configuration from a TOML file."""
    if not path.is_file():
        raise ConfigError(f"config file not found: {path}")

    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {path}: {exc}") from exc

    _reject_unknown_keys(raw, _TOP_LEVEL_KEYS, "")
    if raw.get("schema_version") != 1:
        raise ConfigError(f"unsupported schema_version: {raw.get('schema_version')!r}")

    paths = _parse_paths(_require_table(raw.get("paths"), "paths"))
    docker_binary, docker_memory, docker_cpus, docker_pids_limit = _parse_docker(
        raw.get("docker", {})
    )
    max_infra_retries, backoff_seconds = _parse_retry(raw.get("retry", {}))
    keep_workspace_tarball = _parse_artifacts(raw.get("artifacts", {}))

    return HarnessConfig(
        waves_dir=paths["waves_dir"],
        runs_dir=paths["runs_dir"],
        db_path=paths["db_path"],
        git_cache_dir=paths["git_cache_dir"],
        agents_dir=paths["agents_dir"],
        pricing_file=paths["pricing_file"],
        docker_binary=docker_binary,
        docker_memory=docker_memory,
        docker_cpus=docker_cpus,
        docker_pids_limit=docker_pids_limit,
        max_infra_retries=max_infra_retries,
        backoff_seconds=backoff_seconds,
        keep_workspace_tarball=keep_workspace_tarball,
    )
