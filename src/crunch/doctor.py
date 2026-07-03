"""Preflight diagnostics for the harness."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from crunch.agents.base import AgentConfig, load_agent_config
from crunch.config import HarnessConfig
from crunch.dockerio import DockerClient
from crunch.errors import ConfigError
from crunch.pricing import load_pricing
from crunch.store import ResultsStore

_PATH_KEYS = ("waves_dir", "runs_dir", "db_path", "git_cache_dir", "agents_dir")


@dataclass(frozen=True, slots=True)
class DoctorCheck:
    name: str
    ok: bool
    detail: str


def _probe_dir_writable(path: Path) -> str | None:
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return f"cannot create directory: {exc}"
    probe = path / f".crunch-write-probe-{os.getpid()}"
    try:
        probe.write_text("", encoding="utf-8")
    except OSError as exc:
        return f"not writable: {exc}"
    finally:
        probe.unlink(missing_ok=True)
    return None


def _check_docker_version(docker: DockerClient) -> DoctorCheck:
    result = docker.version()
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        return DoctorCheck("docker_version", False, stderr or "docker version failed")
    stdout = result.stdout.decode("utf-8", errors="replace").strip()
    detail = stdout.splitlines()[0] if stdout else "reachable"
    return DoctorCheck("docker_version", True, detail)


def _check_paths_writable(cfg: HarnessConfig) -> DoctorCheck:
    problems: list[str] = []
    for key in _PATH_KEYS:
        path = getattr(cfg, key)
        target = path.parent if key == "db_path" else path
        error = _probe_dir_writable(target)
        if error is not None:
            problems.append(f"{key}: {error}")
    if problems:
        return DoctorCheck("paths_writable", False, "; ".join(problems))
    return DoctorCheck("paths_writable", True, "ok")


def _check_db_openable(cfg: HarnessConfig) -> DoctorCheck:
    try:
        with ResultsStore(cfg.db_path) as store:
            store.init_schema()
    except OSError as exc:
        return DoctorCheck("db_openable", False, str(exc))
    return DoctorCheck("db_openable", True, str(cfg.db_path))


def _discover_agent_configs(agents_dir: Path) -> list[tuple[str, AgentConfig | None, str | None]]:
    if not agents_dir.is_dir():
        return []
    discovered: list[tuple[str, AgentConfig | None, str | None]] = []
    for path in sorted(agents_dir.glob("*.yaml")):
        try:
            config = load_agent_config(path)
        except ConfigError as exc:
            discovered.append((path.stem, None, str(exc)))
        else:
            discovered.append((config.name, config, None))
    return discovered


def _check_agent_env(name: str, config: AgentConfig | None, error: str | None) -> DoctorCheck:
    check_name = f"agent_env:{name}"
    if config is None:
        return DoctorCheck(check_name, False, error or "agent config invalid")
    missing = [var_name for var_name in config.env_passthrough if var_name not in os.environ]
    if missing:
        return DoctorCheck(check_name, False, f"unset: {', '.join(missing)}")
    return DoctorCheck(check_name, True, "ok")


def _check_pricing(
    agent: str,
    model: str,
    pricing_table: dict[str, object] | None,
    pricing_error: str | None,
) -> DoctorCheck:
    check_name = f"pricing:{agent}/{model}"
    if pricing_error is not None:
        return DoctorCheck(check_name, False, pricing_error)
    if pricing_table is None:
        return DoctorCheck(check_name, False, "pricing table unavailable")
    if model not in pricing_table:
        return DoctorCheck(check_name, False, f"model {model!r} missing from pricing table")
    return DoctorCheck(check_name, True, "ok")


def run_doctor(cfg: HarnessConfig, docker: DockerClient) -> list[DoctorCheck]:
    """Run preflight checks in the order defined by T25."""
    checks: list[DoctorCheck] = []
    checks.append(_check_docker_version(docker))
    checks.append(_check_paths_writable(cfg))
    checks.append(_check_db_openable(cfg))

    agents = _discover_agent_configs(cfg.agents_dir)
    for name, config, error in agents:
        checks.append(_check_agent_env(name, config, error))

    pricing_table: dict[str, object] | None
    pricing_error: str | None
    try:
        pricing_table = dict(load_pricing(cfg.pricing_file))
        pricing_error = None
    except ConfigError as exc:
        pricing_table = None
        pricing_error = str(exc)

    for name, config, _error in agents:
        if config is None:
            continue
        for model in config.models:
            checks.append(_check_pricing(name, model, pricing_table, pricing_error))

    return checks
