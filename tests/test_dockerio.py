"""Tests for the docker CLI wrapper."""

from __future__ import annotations

import json
import os
import stat
import textwrap
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import pytest

from crunch.dockerio import DockerClient, Mount
from crunch.errors import DockerError


def _write_python_shim(path: Path, body: str) -> Path:
    path.write_text(
        "#!/usr/bin/env python3\n" + textwrap.dedent(body),
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


@contextmanager
def _shim_on_path(tmp_path: Path, body: str) -> Generator[Path, None, None]:
    shim = _write_python_shim(tmp_path / "docker", body)
    old_path = os.environ.get("PATH", "")
    os.environ["PATH"] = f"{tmp_path}:{old_path}"
    try:
        yield shim
    finally:
        os.environ["PATH"] = old_path


def _recorded_argv(log_path: Path) -> list[list[str]]:
    if not log_path.exists():
        return []
    return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line]


def test_run_container_argv(tmp_path: Path) -> None:
    log_path = tmp_path / "argv.log"
    body = f"""
    import json
    import sys
    with open({str(log_path)!r}, "a", encoding="utf-8") as log:
        json.dump(sys.argv[1:], log)
        log.write("\\n")
    """
    with _shim_on_path(tmp_path, body):
        client = DockerClient(binary=str(tmp_path / "docker"))
        source = tmp_path / "workspace"
        source.mkdir()
        result = client.run_container(
            "alpine:3.20",
            ["true"],
            name="crunch-test",
            mounts=[Mount(source=source, target="/workspace", read_only=True)],
            network=None,
            workdir="/workspace",
            memory="8g",
            cpus=4.0,
            pids_limit=4096,
        )

    assert result.exit_code == 0
    assert result.timed_out is False
    argv = _recorded_argv(log_path)[0]
    assert "run" in argv
    assert "--network" in argv
    assert argv[argv.index("--network") + 1] == "none"
    mount = argv[argv.index("-v") + 1]
    assert mount.endswith(":/workspace:ro") or mount.endswith(":/workspace:ro,z")
    assert argv[argv.index("--workdir") + 1] == "/workspace"
    assert argv[argv.index("--memory") + 1] == "8g"
    assert argv[argv.index("--cpus") + 1] == "4.0"
    assert argv[argv.index("--pids-limit") + 1] == "4096"
    assert argv[argv.index("--name") + 1] == "crunch-test"


def test_env_via_env_file(tmp_path: Path) -> None:
    log_path = tmp_path / "argv.log"
    env_value = "super-secret-value"
    body = f"""
    import json
    import sys
    with open({str(log_path)!r}, "a", encoding="utf-8") as log:
        json.dump(sys.argv[1:], log)
        log.write("\\n")
    """
    with _shim_on_path(tmp_path, body):
        client = DockerClient(binary=str(tmp_path / "docker"))
        client.run_container(
            "alpine:3.20",
            ["true"],
            name="crunch-env",
            env={"API_KEY": env_value},
        )

    argv = _recorded_argv(log_path)[0]
    assert env_value not in argv
    env_file = argv[argv.index("--env-file") + 1]
    assert Path(env_file).exists() is False
    assert argv[argv.index("--env") + 1] == "API_KEY"


def test_timeout_kills_and_reports(tmp_path: Path) -> None:
    log_path = tmp_path / "argv.log"
    body = f"""
    import json
    import sys
    import time
    with open({str(log_path)!r}, "a", encoding="utf-8") as log:
        json.dump(sys.argv[1:], log)
        log.write("\\n")
    if len(sys.argv) > 1 and sys.argv[1] == "run":
        time.sleep(5)
    """
    with _shim_on_path(tmp_path, body):
        client = DockerClient(binary=str(tmp_path / "docker"))
        result = client.run_container(
            "alpine:3.20",
            ["sleep", "5"],
            name="crunch-timeout",
            timeout_seconds=1,
        )

    assert result.timed_out is True
    assert result.exit_code == -1
    invocations = _recorded_argv(log_path)
    assert any(inv[0] == "kill" and "crunch-timeout" in inv for inv in invocations)


def test_build_failure_raises(tmp_path: Path) -> None:
    body = """
    import sys
    print("build exploded", file=sys.stderr)
    raise SystemExit(1)
    """
    with _shim_on_path(tmp_path, body):
        client = DockerClient(binary=str(tmp_path / "docker"))
        with pytest.raises(DockerError, match="build exploded"):
            client.build_image(tmp_path, "crunch-test:fail")


@pytest.mark.docker
def test_real_docker_roundtrip() -> None:
    client = DockerClient()
    result = client.run_container("alpine:3.20", ["true"], name="crunch-real-roundtrip")
    assert result.exit_code == 0
    assert result.timed_out is False
    client.remove_container("crunch-real-roundtrip")
