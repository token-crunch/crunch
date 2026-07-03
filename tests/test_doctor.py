"""Tests for crunch.doctor and related CLI commands."""

from __future__ import annotations

import stat
import textwrap
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import pytest
from typer.testing import CliRunner

from crunch.cli import app
from crunch.config import HarnessConfig, load_config
from crunch.dockerio import DockerClient
from crunch.doctor import DoctorCheck, run_doctor
from crunch.store import ResultsStore

runner = CliRunner()


def _write_python_shim(path: Path, body: str) -> Path:
    path.write_text(
        "#!/usr/bin/env python3\n" + textwrap.dedent(body),
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


@contextmanager
def _docker_shim(tmp_path: Path, body: str) -> Generator[Path, None, None]:
    shim = _write_python_shim(tmp_path / "docker", body)
    yield shim


def _minimal_toml(tmp_path: Path, *, docker_binary: str = "docker") -> Path:
    waves = tmp_path / "waves"
    runs = tmp_path / "runs"
    db = tmp_path / "results.db"
    git_cache = tmp_path / "git-cache"
    agents = tmp_path / "agents"
    pricing = tmp_path / "pricing.yaml"
    agents.mkdir(parents=True)
    config_path = tmp_path / "crunch.toml"
    config_path.write_text(
        f"""
schema_version = 1

[paths]
waves_dir = "{waves}"
runs_dir = "{runs}"
db_path = "{db}"
git_cache_dir = "{git_cache}"
agents_dir = "{agents}"
pricing_file = "{pricing}"

[docker]
binary = "{docker_binary}"
""",
        encoding="utf-8",
    )
    return config_path


def _write_agent(
    agents_dir: Path,
    *,
    name: str = "echo",
    models: tuple[str, ...] = ("echo-1",),
    env_passthrough: tuple[str, ...] = (),
) -> None:
    env_lines = "\n".join(f"  - {var}" for var in env_passthrough) or "  []"
    model_lines = "\n".join(f'  - "{model}"' for model in models)
    agents_dir.mkdir(parents=True, exist_ok=True)
    (agents_dir / f"{name}.yaml").write_text(
        f"""
schema_version: 1
name: {name}
kind: echo
models:
{model_lines}
env_passthrough:
{env_lines}
api_endpoints: []
extra: {{}}
""",
        encoding="utf-8",
    )


def _write_pricing(path: Path, models: tuple[str, ...]) -> None:
    entries = "\n".join(
        f"""  {model!r}:
    input_per_mtok: 0.0
    output_per_mtok: 0.0
    cache_read_per_mtok: 0.0
    cache_write_per_mtok: 0.0"""
        for model in models
    )
    path.write_text(
        f"schema_version: 1\nmodels:\n{entries}\n",
        encoding="utf-8",
    )


def _healthy_config(tmp_path: Path, docker_binary: Path) -> tuple[Path, HarnessConfig]:
    config_path = _minimal_toml(tmp_path, docker_binary=str(docker_binary))
    cfg = load_config(config_path)
    _write_agent(cfg.agents_dir)
    _write_pricing(cfg.pricing_file, ("echo-1",))
    for directory in (cfg.waves_dir, cfg.runs_dir, cfg.git_cache_dir):
        directory.mkdir(parents=True, exist_ok=True)
    return config_path, cfg


def _docker_ok_body() -> str:
    return """
    import sys
    if sys.argv[1:] == ["version"]:
        print("Client: Docker Engine 24.0.0")
        sys.exit(0)
    sys.exit(1)
    """


def _docker_fail_body() -> str:
    return """
    import sys
    if sys.argv[1:] == ["version"]:
        sys.stderr.write("cannot connect to docker daemon\\n")
        sys.exit(1)
    sys.exit(1)
    """


def _render_checks(checks: list[DoctorCheck]) -> str:
    return "\n".join(
        f"{'ok' if check.ok else 'FAIL'} {check.name} {check.detail}" for check in checks
    )


def _check_names(checks: list[DoctorCheck]) -> list[str]:
    return [check.name for check in checks]


def test_all_green_exit_0(tmp_path: Path) -> None:
    with _docker_shim(tmp_path, _docker_ok_body()) as docker_bin:
        config_path, _cfg = _healthy_config(tmp_path, docker_bin)
        result = runner.invoke(app, ["doctor", "--config", str(config_path)])
    assert result.exit_code == 0
    assert "FAIL" not in result.output
    assert "docker_version" in result.output
    assert "paths_writable" in result.output
    assert "db_openable" in result.output
    assert "agent_env:echo" in result.output
    assert "pricing:echo/echo-1" in result.output


def test_missing_env_var_detected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    planted_value = "super-secret-api-key-value-12345"
    monkeypatch.setenv("TEST_DOCTOR_ENV", planted_value)
    monkeypatch.delenv("MISSING_DOCTOR_ENV", raising=False)
    with _docker_shim(tmp_path, _docker_ok_body()) as docker_bin:
        config_path = _minimal_toml(tmp_path, docker_binary=str(docker_bin))
        cfg = load_config(config_path)
        for directory in (cfg.waves_dir, cfg.runs_dir, cfg.git_cache_dir):
            directory.mkdir(parents=True, exist_ok=True)
        _write_pricing(cfg.pricing_file, ("needs-model",))
        _write_agent(
            cfg.agents_dir,
            name="needs-env",
            models=("needs-model",),
            env_passthrough=("TEST_DOCTOR_ENV", "MISSING_DOCTOR_ENV"),
        )
        checks = run_doctor(cfg, DockerClient(str(docker_bin)))
        output = _render_checks(checks)

    env_check = next(check for check in checks if check.name == "agent_env:needs-env")
    assert env_check.ok is False
    assert "MISSING_DOCTOR_ENV" in env_check.detail
    assert planted_value not in env_check.detail
    assert planted_value not in output
    assert all(check.ok for check in checks if check.name != env_check.name)


def test_unreachable_docker_detected(tmp_path: Path) -> None:
    with _docker_shim(tmp_path, _docker_fail_body()) as docker_bin:
        _config_path, cfg = _healthy_config(tmp_path, docker_bin)
        checks = run_doctor(cfg, DockerClient(str(docker_bin)))

    docker_check = checks[0]
    assert docker_check.name == "docker_version"
    assert docker_check.ok is False
    assert all(check.ok for check in checks[1:])


def test_pricing_gap_detected(tmp_path: Path) -> None:
    with _docker_shim(tmp_path, _docker_ok_body()) as docker_bin:
        _config_path, cfg = _healthy_config(tmp_path, docker_bin)
        _write_agent(cfg.agents_dir, models=("echo-1", "missing-model"))
        _write_pricing(cfg.pricing_file, ("echo-1",))
        checks = run_doctor(cfg, DockerClient(str(docker_bin)))

    pricing_check = next(check for check in checks if check.name == "pricing:echo/missing-model")
    assert pricing_check.ok is False
    assert "missing from pricing table" in pricing_check.detail
    assert all(check.ok for check in checks if check.name != "pricing:echo/missing-model")


def test_run_doctor_check_order_and_names(tmp_path: Path) -> None:
    with _docker_shim(tmp_path, _docker_ok_body()) as docker_bin:
        _config_path, cfg = _healthy_config(tmp_path, docker_bin)
        checks = run_doctor(cfg, DockerClient(str(docker_bin)))

    assert _check_names(checks) == [
        "docker_version",
        "paths_writable",
        "db_openable",
        "agent_env:echo",
        "pricing:echo/echo-1",
    ]


def test_flag_task_cli(tmp_path: Path) -> None:
    config_path = _minimal_toml(tmp_path)
    cfg = load_config(config_path)
    store = ResultsStore(cfg.db_path)
    store.init_schema()
    store.insert_wave("wave-001")
    store.upsert_task("wave-001", "fix-evict", "abc123")
    store.close()

    result = runner.invoke(
        app,
        [
            "task",
            "flag",
            "wave-001",
            "fix-evict",
            "--reason",
            "verifier depends on wall clock",
            "--config",
            str(config_path),
        ],
    )
    assert result.exit_code == 0

    with ResultsStore(cfg.db_path) as flagged_store:
        assert flagged_store.flagged_tasks("wave-001") == [
            ("fix-evict", "verifier depends on wall clock")
        ]

    missing = runner.invoke(
        app,
        [
            "task",
            "flag",
            "wave-001",
            "missing-task",
            "--reason",
            "should fail",
            "--config",
            str(config_path),
        ],
    )
    assert missing.exit_code == 2
