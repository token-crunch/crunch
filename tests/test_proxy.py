"""Tests for the egress proxy sidecar."""

from __future__ import annotations

import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast
from unittest.mock import patch

import pytest

from crunch.agents.base import AgentConfig
from crunch.config import HarnessConfig
from crunch.dockerio import DockerClient, DockerRunResult, Mount
from crunch.errors import ConfigError
from crunch.models import ContextStrategy, RunKey, RunStatus, WaveStatus
from crunch.proxy import (
    ProxyHandle,
    render_filter_file,
    render_tinyproxy_conf,
    start_proxy,
    stop_proxy,
)
from crunch.runner import RunRequest, execute_attempt
from crunch.store import ResultsStore
from crunch.taskspec import load_task
from crunch.verifier import VerifierResult
from crunch.wave import freeze_wave, verify_freeze

EXAMPLE_WAVE = Path(__file__).parent.parent / "examples" / "waves" / "wave-000-example"
PRICING = Path(__file__).parent.parent / "configs" / "pricing.yaml"


def test_filter_file_rendering() -> None:
    rendered = render_filter_file(["api.anthropic.com", "statsig.anthropic.com"])
    assert rendered == ("^api\\.anthropic\\.com$\n^statsig\\.anthropic\\.com$\n")


def test_bad_domain_rejected() -> None:
    with pytest.raises(ConfigError, match="evil domain/"):
        render_filter_file(["evil domain/"])


def test_tinyproxy_conf_rendering() -> None:
    assert render_tinyproxy_conf("/etc/crunch/filter") == (
        'Port 8888\nFilterDefaultDeny Yes\nFilter "/etc/crunch/filter"\nConnectPort 443\n'
    )


@dataclass
class RecordedRun:
    image: str
    command: Sequence[str]
    name: str
    mounts: Sequence[Mount]
    network: str | None
    additional_networks: Sequence[str]
    env: Mapping[str, str] | None
    detach: bool


class ProxyFakeDocker(DockerClient):
    def __init__(self) -> None:
        super().__init__(binary="docker")
        self.created_networks: list[tuple[str, bool]] = []
        self.runs: list[RecordedRun] = []
        self.removed_containers: list[str] = []
        self.removed_networks: list[str] = []
        self._images: set[str] = set()

    def image_exists(self, tag: str) -> bool:
        return tag in self._images

    def build_image(self, context_dir: Path, tag: str, dockerfile: Path | None = None) -> None:
        del context_dir, dockerfile
        self._images.add(tag)

    def create_network(self, name: str, *, internal: bool) -> None:
        self.created_networks.append((name, internal))

    def container_ip(self, name: str, network: str) -> str:
        del name, network
        return "172.30.0.2"

    def resolve_domain_ipv4(self, domain: str) -> str:
        del domain
        return "203.0.113.10"

    def run_container(
        self,
        image: str,
        command: Sequence[str],
        *,
        name: str,
        mounts: Sequence[Mount] = (),
        env: Mapping[str, str] | None = None,
        network: str | None = None,
        additional_networks: Sequence[str] = (),
        workdir: str | None = None,
        memory: str | None = None,
        cpus: float | None = None,
        pids_limit: int | None = None,
        timeout_seconds: int | None = None,
        stdout_path: Path | None = None,
        stderr_path: Path | None = None,
        detach: bool = False,
        extra_hosts: Sequence[str] = (),
    ) -> DockerRunResult:
        del (
            workdir,
            memory,
            cpus,
            pids_limit,
            timeout_seconds,
            stdout_path,
            stderr_path,
            extra_hosts,
        )
        self.runs.append(
            RecordedRun(
                image=image,
                command=list(command),
                name=name,
                mounts=list(mounts),
                network=network,
                additional_networks=tuple(additional_networks),
                env=dict(env) if env is not None else None,
                detach=detach,
            )
        )
        return DockerRunResult(exit_code=0, timed_out=False, duration_seconds=0.1)

    def remove_container(self, name: str) -> None:
        self.removed_containers.append(name)

    def remove_network(self, name: str) -> None:
        self.removed_networks.append(name)

    def container_running(self, name: str) -> bool:
        del name
        return False


def test_start_proxy_builds_and_wires(tmp_path: Path) -> None:
    docker = ProxyFakeDocker()
    handle = start_proxy("abc123", ["api.example.com"], docker, tmp_path / "proxy")

    assert handle.network == "crunch-net-abc123"
    assert handle.container == "crunch-proxy-abc123"
    assert handle.proxy_url == "http://172.30.0.2:8888"
    assert docker.created_networks == [("crunch-net-abc123", True)]
    assert len(docker.runs) == 1
    proxy_run = docker.runs[0]
    assert proxy_run.image == "crunch-proxy:1"
    assert proxy_run.network == "bridge"
    assert proxy_run.additional_networks == ("crunch-net-abc123",)
    assert proxy_run.detach is True


def test_stop_proxy_idempotent() -> None:
    docker = ProxyFakeDocker()
    handle = ProxyHandle(
        network="crunch-net-x", container="crunch-proxy-x", proxy_url="http://1.2.3.4:8888"
    )
    stop_proxy(handle, docker)
    stop_proxy(handle, docker)
    assert docker.removed_containers == ["crunch-proxy-x", "crunch-proxy-x"]
    assert docker.removed_networks == ["crunch-net-x", "crunch-net-x"]


@dataclass
class RunnerProxyStore:
    status: WaveStatus

    def get_wave_status(self, wave_id: str) -> WaveStatus:
        del wave_id
        return self.status

    def next_attempt(self, key: RunKey) -> int:
        del key
        return 1

    def insert_run(self, record: object) -> None:
        del record


def _frozen_example_wave(tmp_path: Path) -> Path:
    wave_dir = tmp_path / "waves" / "wave-000-example"
    shutil.copytree(EXAMPLE_WAVE, wave_dir)
    store = ResultsStore(tmp_path / "results.db")
    store.init_schema()
    store.insert_wave("wave-000-example")
    freeze_wave(wave_dir, PRICING, store)
    store.close()
    assert verify_freeze(wave_dir)
    return wave_dir


def _harness_config(tmp_path: Path) -> HarnessConfig:
    return HarnessConfig(
        waves_dir=tmp_path / "waves",
        runs_dir=tmp_path / "runs",
        db_path=tmp_path / "results.db",
        git_cache_dir=tmp_path / "git-cache",
        agents_dir=tmp_path / "agents",
        pricing_file=PRICING,
        docker_binary="docker",
        docker_memory="8g",
        docker_cpus=4.0,
        docker_pids_limit=4096,
        max_infra_retries=2,
        backoff_seconds=30,
        keep_workspace_tarball=True,
    )


class RunnerProxyDocker(ProxyFakeDocker):
    def __init__(self) -> None:
        super().__init__()
        self.agent_runs: list[RecordedRun] = []

    def run_container(
        self,
        image: str,
        command: Sequence[str],
        *,
        name: str,
        mounts: Sequence[Mount] = (),
        env: Mapping[str, str] | None = None,
        network: str | None = None,
        additional_networks: Sequence[str] = (),
        workdir: str | None = None,
        memory: str | None = None,
        cpus: float | None = None,
        pids_limit: int | None = None,
        timeout_seconds: int | None = None,
        stdout_path: Path | None = None,
        stderr_path: Path | None = None,
        detach: bool = False,
        extra_hosts: Sequence[str] = (),
    ) -> DockerRunResult:
        result = super().run_container(
            image,
            command,
            name=name,
            mounts=mounts,
            env=env,
            network=network,
            additional_networks=additional_networks,
            workdir=workdir,
            memory=memory,
            cpus=cpus,
            pids_limit=pids_limit,
            timeout_seconds=timeout_seconds,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
            detach=detach,
            extra_hosts=extra_hosts,
        )
        if name.startswith("crunch-agent-"):
            self.agent_runs.append(self.runs[-1])
            if stdout_path is not None:
                stdout_path.parent.mkdir(parents=True, exist_ok=True)
                stdout_path.write_text(
                    '{"type":"result","cost_usd":0.0,'
                    '"usage":{"input_tokens":1,"output_tokens":1}}\n',
                    encoding="utf-8",
                )
            if stderr_path is not None:
                stderr_path.parent.mkdir(parents=True, exist_ok=True)
                stderr_path.write_bytes(b"")
        return result


def test_runner_wires_proxy_env(tmp_path: Path) -> None:
    wave_dir = _frozen_example_wave(tmp_path)
    cfg = _harness_config(tmp_path)
    task = load_task(wave_dir / "tasks" / "echo-roundtrip")
    agent_config = AgentConfig(
        name="proxy-echo",
        kind="echo",
        models=("echo-1",),
        env_passthrough=(),
        api_endpoints=("api.example.com",),
        extra={},
    )
    request = RunRequest(
        task=task,
        agent_config=agent_config,
        model="echo-1",
        strategy=ContextStrategy.NONE,
        run_index=0,
        limits=task.limits,
    )
    docker = RunnerProxyDocker()

    with (
        patch("crunch.runner_agent.inject_context"),
        patch(
            "crunch.runner_record.run_verifier",
            return_value=VerifierResult(passed=True, score=1.0, flaky=False, exit_code=0),
        ),
    ):
        record = execute_attempt(
            request,
            "wave-000-example",
            1,
            cfg,
            cast(ResultsStore, RunnerProxyStore(status=WaveStatus.FROZEN)),
            docker,
        )

    assert record.status == RunStatus.PASSED
    assert len(docker.agent_runs) == 1
    agent_run = docker.agent_runs[0]
    assert agent_run.network is not None
    assert agent_run.network.startswith("crunch-net-")
    assert agent_run.env is not None
    assert agent_run.env["HTTP_PROXY"].startswith("http://")
    assert agent_run.env["HTTPS_PROXY"] == agent_run.env["HTTP_PROXY"]
    assert agent_run.env["NO_PROXY"] == ""
    proxy_container = next(run for run in docker.runs if run.name.startswith("crunch-proxy-"))
    assert proxy_container.name in docker.removed_containers
    assert agent_run.network in docker.removed_networks


_EXAMPLE_IP = "93.184.216.34"
_EGRESS_HOSTS = (
    f"example.com:{_EXAMPLE_IP}",
    f"notallowed.example:{_EXAMPLE_IP}",
)


def _proxy_http_check_cmd(proxy_url: str, host: str) -> list[str]:
    proxy_host, proxy_port = proxy_url.removeprefix("http://").split(":", 1)
    return [
        "sh",
        "-c",
        (
            f"printf 'GET http://{host}/ HTTP/1.0\r\nHost: {host}\r\n\r\n' | "
            f"nc -w 10 {proxy_host} {proxy_port} | head -1 | awk '{{print $2}}'"
        ),
    ]


@pytest.mark.docker
def test_egress_blocked(tmp_path: Path) -> None:
    docker = DockerClient()
    scratch = tmp_path / "proxy"
    handle = start_proxy("egress-test", ["example.com"], docker, scratch)
    allowed_out = tmp_path / "allowed.out"
    denied_out = tmp_path / "denied.out"
    direct_out = tmp_path / "direct.out"
    try:
        allowed = docker.run_container(
            "alpine:3.20",
            _proxy_http_check_cmd(handle.proxy_url, "example.com"),
            name="crunch-egress-allowed",
            network=handle.network,
            extra_hosts=_EGRESS_HOSTS,
            timeout_seconds=120,
            stdout_path=allowed_out,
        )
        denied = docker.run_container(
            "alpine:3.20",
            _proxy_http_check_cmd(handle.proxy_url, "notallowed.example"),
            name="crunch-egress-denied",
            network=handle.network,
            extra_hosts=_EGRESS_HOSTS,
            timeout_seconds=120,
            stdout_path=denied_out,
        )
        direct = docker.run_container(
            "alpine:3.20",
            [
                "sh",
                "-c",
                (
                    "wget -q -O /dev/null -S --timeout=5 http://example.com/ 2>&1 | "
                    "grep '  HTTP/' | tail -1 | awk '{print $2}' || true"
                ),
            ],
            name="crunch-egress-direct",
            network=handle.network,
            extra_hosts=_EGRESS_HOSTS,
            timeout_seconds=30,
            stdout_path=direct_out,
        )
    finally:
        for name in (
            "crunch-egress-allowed",
            "crunch-egress-denied",
            "crunch-egress-direct",
        ):
            docker.remove_container(name)
        stop_proxy(handle, docker)

    assert allowed.exit_code == 0
    assert denied.exit_code == 0
    assert "200" in allowed_out.read_text(encoding="utf-8")
    assert "403" in denied_out.read_text(encoding="utf-8")
    direct_code = direct_out.read_text(encoding="utf-8").strip()
    assert direct.timed_out or direct.exit_code != 0 or direct_code in {"", "000"}
