"""Tests for the run orchestrator."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import cast
from unittest.mock import patch

import pytest

from crunch import __version__
from crunch import contextinject as contextinject_mod
from crunch import workspace as workspace_mod
from crunch.agents.base import AgentAdapter, load_agent_config
from crunch.config import HarnessConfig
from crunch.dockerio import DockerClient, DockerRunResult, Mount
from crunch.errors import DockerError, WaveStateError
from crunch.models import ContextStrategy, FailureDetail, RunKey, RunStatus, WaveStatus
from crunch.runner import (
    RunRequest,
    classify_failure,
    execute_attempt,
    execute_run,
    run_dir_for,
)
from crunch.store import ResultsStore
from crunch.taskspec import Task, load_task
from crunch.verifier import VerifierResult
from crunch.wave import freeze_wave, verify_freeze

EXAMPLE_WAVE = Path(__file__).parent.parent / "examples" / "waves" / "wave-000-example"
PRICING = Path(__file__).parent.parent / "configs" / "pricing.yaml"
ECHO_CONFIG = Path(__file__).parent.parent / "configs" / "agents" / "echo.yaml"


@dataclass
class RecordedRun:
    image: str
    command: Sequence[str]
    name: str
    mounts: Sequence[Mount]
    network: str | None
    env: Mapping[str, str] | None


class FakeDockerClient(DockerClient):
    """Test double recording docker operations in call order."""

    def __init__(self, *, agent_exit: int = 0, agent_timed_out: bool = False) -> None:
        super().__init__(binary="docker")
        self.calls: list[str] = []
        self.builds: list[tuple[Path, str]] = []
        self.runs: list[RecordedRun] = []
        self.removed_containers: list[str] = []
        self.removed_networks: list[str] = []
        self._agent_exit = agent_exit
        self._agent_timed_out = agent_timed_out
        self._images: set[str] = set()
        self.run_container_raises: Exception | None = None

    def image_exists(self, tag: str) -> bool:
        self.calls.append(f"image_exists:{tag}")
        return tag in self._images

    def build_image(self, context_dir: Path, tag: str, dockerfile: Path | None = None) -> None:
        del dockerfile
        self.calls.append(f"build:{tag}")
        self.builds.append((context_dir, tag))
        self._images.add(tag)

    def pull_image(self, ref: str) -> None:
        self.calls.append(f"pull:{ref}")
        self._images.add(ref)

    def create_network(self, name: str, *, internal: bool) -> None:
        del internal
        self.calls.append(f"create_network:{name}")

    def container_ip(self, name: str, network: str) -> str:
        del name, network
        return "172.30.0.2"

    def container_running(self, name: str) -> bool:
        del name
        return False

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
    ) -> DockerRunResult:
        del workdir, memory, cpus, pids_limit, timeout_seconds, detach, additional_networks
        if self.run_container_raises is not None:
            raise self.run_container_raises
        self.calls.append(f"run:{name}:{image}")
        self.runs.append(
            RecordedRun(
                image=image,
                command=list(command),
                name=name,
                mounts=list(mounts),
                network=network,
                env=dict(env) if env is not None else None,
            )
        )
        if stdout_path is not None:
            stdout_path.parent.mkdir(parents=True, exist_ok=True)
            stdout_path.write_text(
                '{"type":"result","cost_usd":0.0,"usage":{"input_tokens":1,"output_tokens":1}}\n',
                encoding="utf-8",
            )
        if stderr_path is not None:
            stderr_path.parent.mkdir(parents=True, exist_ok=True)
            stderr_path.write_bytes(b"")
        return DockerRunResult(
            exit_code=-1 if self._agent_timed_out else self._agent_exit,
            timed_out=self._agent_timed_out,
            duration_seconds=1.5,
        )

    def kill_container(self, name: str) -> None:
        self.calls.append(f"kill:{name}")

    def remove_container(self, name: str) -> None:
        self.calls.append(f"remove_container:{name}")
        self.removed_containers.append(name)

    def remove_network(self, name: str) -> None:
        self.calls.append(f"remove_network:{name}")
        self.removed_networks.append(name)


@dataclass
class RecordingStore:
    """Minimal store double recording inserts and attempt numbers."""

    status: WaveStatus = WaveStatus.FROZEN
    inserted: list[object] = field(default_factory=list)
    flagged: list[tuple[str, str, str]] = field(default_factory=list)
    _attempt_counter: int = 0

    def get_wave_status(self, wave_id: str) -> WaveStatus:
        del wave_id
        return self.status

    def next_attempt(self, key: RunKey) -> int:
        del key
        self._attempt_counter += 1
        return self._attempt_counter

    def insert_run(self, record: object) -> None:
        self.inserted.append(record)

    def flag_task(self, wave_id: str, task_id: str, reason: str) -> None:
        self.flagged.append((wave_id, task_id, reason))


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


def _run_request(wave_dir: Path) -> RunRequest:
    task = load_task(wave_dir / "tasks" / "echo-roundtrip")
    agent_config = load_agent_config(ECHO_CONFIG)
    return RunRequest(
        task=task,
        agent_config=agent_config,
        model="echo-1",
        strategy=ContextStrategy.NONE,
        run_index=0,
        limits=task.limits,
    )


def _append_step(order: list[str], step: str) -> None:
    order.append(step)


def _materialize_recording(
    order: list[str],
    real: Callable[[Task, Path, Path], None],
    task: Task,
    dest: Path,
    cache: Path,
) -> None:
    order.append("materialize")
    real(task, dest, cache)


def _inject_recording(
    order: list[str],
    real: Callable[..., tuple[Path, ...]],
    task: Task,
    strategy: ContextStrategy,
    ws: Path,
    adapter: AgentAdapter,
) -> tuple[Path, ...]:
    order.append("inject")
    return real(task, strategy, ws, adapter)


def _verifier_recording(order: list[str], *args: object, **kwargs: object) -> VerifierResult:
    del args, kwargs
    order.append("verifier")
    return VerifierResult(passed=True, score=1.0, flaky=False, exit_code=0)


def _instrument_docker(order: list[str], docker: FakeDockerClient) -> None:
    original_build = FakeDockerClient.build_image
    original_run = FakeDockerClient.run_container

    def build_with_order(
        self: FakeDockerClient,
        context_dir: Path,
        tag: str,
        dockerfile: Path | None = None,
    ) -> None:
        order.append("build")
        original_build(self, context_dir, tag, dockerfile=dockerfile)

    def run_with_order(
        self: FakeDockerClient,
        image: str,
        command: Sequence[str],
        *,
        name: str,
        mounts: Sequence[Mount] = (),
        env: Mapping[str, str] | None = None,
        network: str | None = None,
        workdir: str | None = None,
        memory: str | None = None,
        cpus: float | None = None,
        pids_limit: int | None = None,
        timeout_seconds: int | None = None,
        stdout_path: Path | None = None,
        stderr_path: Path | None = None,
        detach: bool = False,
    ) -> DockerRunResult:
        order.append("run_agent")
        return original_run(
            self,
            image,
            command,
            name=name,
            mounts=mounts,
            env=env,
            network=network,
            workdir=workdir,
            memory=memory,
            cpus=cpus,
            pids_limit=pids_limit,
            timeout_seconds=timeout_seconds,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
            detach=detach,
        )

    docker.build_image = build_with_order.__get__(docker, FakeDockerClient)
    docker.run_container = run_with_order.__get__(docker, FakeDockerClient)


def test_run_dir_layout(tmp_path: Path) -> None:
    key = RunKey(
        wave_id="wave-001",
        task_id="fix-evict",
        agent="claude-code",
        model="deepseek/deepseek-v3.2",
        context_strategy=ContextStrategy.AGENTS_MD,
        run_index=2,
        harness_version="1.0.0",
    )
    path = run_dir_for(key, 3, tmp_path / "runs")
    expected = (
        tmp_path
        / "runs"
        / "wave-001"
        / "fix-evict"
        / "claude-code__deepseek-deepseek-v3.2__agents_md"
        / "r2a3"
    )
    assert path == expected


def test_orchestration_order(tmp_path: Path) -> None:
    _frozen_example_wave(tmp_path)
    cfg = _harness_config(tmp_path)
    request = _run_request(cfg.waves_dir / "wave-000-example")
    order: list[str] = []

    class OrderStore(RecordingStore):
        def insert_run(self, record: object) -> None:
            _append_step(order, "insert")
            super().insert_run(record)

    docker = FakeDockerClient()
    _instrument_docker(order, docker)
    real_materialize = workspace_mod.materialize_workspace
    real_inject = contextinject_mod.inject_context
    materialize = partial(_materialize_recording, order, real_materialize)
    inject = partial(_inject_recording, order, real_inject)
    verifier = partial(_verifier_recording, order)

    with (
        patch("crunch.runner.workspace_mod.materialize_workspace", side_effect=materialize),
        patch("crunch.runner.inject_context", side_effect=inject),
        patch("crunch.runner.run_verifier", side_effect=verifier),
    ):
        execute_attempt(
            request,
            "wave-000-example",
            1,
            cfg,
            cast(ResultsStore, OrderStore()),
            docker,
        )

    assert order.index("materialize") < order.index("inject")
    assert order.index("inject") < order.index("build")
    assert order.index("build") < order.index("run_agent")
    assert order.index("run_agent") < order.index("verifier")
    assert order.index("verifier") < order.index("insert")


def test_teardown_on_agent_error(tmp_path: Path) -> None:
    _frozen_example_wave(tmp_path)
    cfg = _harness_config(tmp_path)
    request = _run_request(cfg.waves_dir / "wave-000-example")
    store = RecordingStore()
    docker = FakeDockerClient()
    docker.run_container_raises = DockerError("agent container failed")

    with (
        patch(
            "crunch.runner.workspace_mod.materialize_workspace",
            side_effect=workspace_mod.materialize_workspace,
        ),
        patch("crunch.runner.inject_context"),
        pytest.raises(DockerError, match="agent container failed"),
    ):
        execute_attempt(
            request,
            "wave-000-example",
            1,
            cfg,
            cast(ResultsStore, store),
            docker,
        )

    assert docker.removed_containers
    assert store.inserted == []


def test_unfrozen_wave_refused(tmp_path: Path) -> None:
    cfg = _harness_config(tmp_path)
    wave_dir = cfg.waves_dir / "wave-draft"
    shutil.copytree(EXAMPLE_WAVE, wave_dir)
    store = ResultsStore(cfg.db_path)
    store.init_schema()
    store.insert_wave("wave-000-example")
    request = _run_request(wave_dir)

    with pytest.raises(WaveStateError, match="not frozen"):
        execute_attempt(request, "wave-000-example", 1, cfg, store, FakeDockerClient())
    store.close()


def test_freeze_mismatch_refused(tmp_path: Path) -> None:
    wave_dir = _frozen_example_wave(tmp_path)
    cfg = _harness_config(tmp_path)
    store = ResultsStore(cfg.db_path)
    store.init_schema()
    request = _run_request(wave_dir)

    verify_sh = wave_dir / "tasks" / "echo-roundtrip" / "verifier" / "verify.sh"
    data = bytearray(verify_sh.read_bytes())
    data[0] ^= 0x01
    verify_sh.write_bytes(bytes(data))
    assert verify_freeze(wave_dir) is False

    with pytest.raises(WaveStateError, match="freeze hash mismatch"):
        execute_attempt(request, "wave-000-example", 1, cfg, store, FakeDockerClient())
    store.close()


@pytest.mark.docker
def test_e2e_echo_pass(tmp_path: Path) -> None:
    wave_dir = _frozen_example_wave(tmp_path)
    cfg = _harness_config(tmp_path)
    store = ResultsStore(cfg.db_path)
    store.init_schema()
    request = _run_request(wave_dir)
    docker = DockerClient()

    record = execute_run(
        request,
        "wave-000-example",
        cfg,
        store,
        docker,
        sleep=lambda _: None,
    )

    assert record.status == RunStatus.PASSED
    assert record.failure_detail is None
    assert record.score == 1.0
    assert record.cost_source == "agent"

    run_dir = cfg.runs_dir / record.run_dir
    for name in (
        "meta.json",
        "metrics.json",
        "transcript.jsonl",
        "workspace.diff",
        "prompt.md",
        "raw/agent-stdout.log",
        "verifier/r1/result.json",
    ):
        assert (run_dir / name).is_file()

    assert "ECHO.txt" in (run_dir / "workspace.diff").read_text(encoding="utf-8")
    transcript_lines = [
        line
        for line in (run_dir / "transcript.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert transcript_lines

    meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta["transcript_schema"] == 1
    assert meta["harness_version"] == __version__

    metrics = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["turns"] == 1
    assert metrics["cost_usd"] == 0.0

    workspace = run_dir / "workspace"
    assert not any(path.name == "prompt.md" for path in workspace.rglob("prompt.md"))

    rows = store.query_runs(waves=["wave-000-example"])
    assert len(rows) == 1
    assert rows[0].run_id == record.run_id
    store.close()


@pytest.mark.parametrize(
    ("timed_out", "exit_code", "parseable", "stderr", "expected"),
    [
        (True, -1, False, "", (RunStatus.FAILED, FailureDetail.TIMEOUT)),
        (False, 1, True, "", (RunStatus.FAILED, FailureDetail.AGENT_CRASH)),
        (False, 1, False, "", (RunStatus.INFRA_ERROR, FailureDetail.AGENT_CRASH)),
        (False, 1, False, "HTTP 502 bad gateway", (RunStatus.INFRA_ERROR, FailureDetail.API_ERROR)),
        (False, 1, False, "rate limit exceeded", (RunStatus.INFRA_ERROR, FailureDetail.API_ERROR)),
        (False, 1, False, "connection reset", (RunStatus.INFRA_ERROR, FailureDetail.API_ERROR)),
        (False, 0, True, "", (RunStatus.PASSED, None)),
    ],
)
def test_classify_failure_matrix(
    timed_out: bool,
    exit_code: int,
    parseable: bool,
    stderr: str,
    expected: tuple[RunStatus, FailureDetail | None],
) -> None:
    result = DockerRunResult(exit_code=exit_code, timed_out=timed_out, duration_seconds=1.0)
    assert classify_failure(result, parseable, stderr) == expected


def test_verifier_pass_wins_over_timeout(tmp_path: Path) -> None:
    _frozen_example_wave(tmp_path)
    cfg = _harness_config(tmp_path)
    request = _run_request(cfg.waves_dir / "wave-000-example")
    store = RecordingStore()
    docker = FakeDockerClient()
    timed_result = (
        DockerRunResult(exit_code=-1, timed_out=True, duration_seconds=1.0),
        None,
        True,
    )

    with (
        patch("crunch.runner.workspace_mod.materialize_workspace"),
        patch("crunch.runner.inject_context"),
        patch("crunch.runner._invoke_agent_container", return_value=timed_result),
        patch(
            "crunch.runner.run_verifier",
            return_value=VerifierResult(passed=True, score=1.0, flaky=False, exit_code=0),
        ),
    ):
        record = execute_attempt(
            request,
            "wave-000-example",
            1,
            cfg,
            cast(ResultsStore, store),
            docker,
        )

    assert record.status == RunStatus.PASSED
    assert record.failure_detail is None


def test_retry_records_all_attempts(tmp_path: Path) -> None:
    _frozen_example_wave(tmp_path)
    cfg = _harness_config(tmp_path)
    request = _run_request(cfg.waves_dir / "wave-000-example")
    store = RecordingStore()
    docker = FakeDockerClient()
    sleeps: list[float] = []
    failures = {"count": 0}
    original_run = FakeDockerClient.run_container

    def flaky_run(self: FakeDockerClient, *args: object, **kwargs: object) -> DockerRunResult:
        failures["count"] += 1
        if failures["count"] <= 2:
            raise DockerError("transient docker failure")
        return original_run(self, *args, **kwargs)  # type: ignore[arg-type]

    docker.run_container = flaky_run.__get__(docker, FakeDockerClient)  # type: ignore[method-assign]

    with (
        patch("crunch.runner.workspace_mod.materialize_workspace"),
        patch("crunch.runner.inject_context"),
        patch(
            "crunch.runner.run_verifier",
            return_value=VerifierResult(passed=True, score=1.0, flaky=False, exit_code=0),
        ),
    ):
        record = execute_run(
            request,
            "wave-000-example",
            cfg,
            cast(ResultsStore, store),
            docker,
            sleep=sleeps.append,
        )

    assert len(store.inserted) == 3
    statuses = [getattr(row, "status") for row in store.inserted]
    assert statuses[:2] == [RunStatus.INFRA_ERROR, RunStatus.INFRA_ERROR]
    assert record.status == RunStatus.PASSED
    assert sleeps == [30.0, 60.0]


def test_exhausted_retries_returns_infra_error(tmp_path: Path) -> None:
    _frozen_example_wave(tmp_path)
    cfg = _harness_config(tmp_path)
    request = _run_request(cfg.waves_dir / "wave-000-example")
    store = RecordingStore()
    docker = FakeDockerClient()
    docker.run_container_raises = DockerError("persistent failure")

    with (
        patch("crunch.runner.workspace_mod.materialize_workspace"),
        patch("crunch.runner.inject_context"),
    ):
        record = execute_run(
            request,
            "wave-000-example",
            cfg,
            cast(ResultsStore, store),
            docker,
            sleep=lambda _: None,
        )

    assert record.status == RunStatus.INFRA_ERROR
    assert len(store.inserted) == 3


def test_flake_flags_task(tmp_path: Path) -> None:
    _frozen_example_wave(tmp_path)
    cfg = _harness_config(tmp_path)
    request = _run_request(cfg.waves_dir / "wave-000-example")
    store = RecordingStore()
    docker = FakeDockerClient()

    with (
        patch("crunch.runner.workspace_mod.materialize_workspace"),
        patch("crunch.runner.inject_context"),
        patch(
            "crunch.runner.run_verifier",
            return_value=VerifierResult(passed=False, score=0.0, flaky=True, exit_code=1),
        ),
    ):
        record = execute_attempt(
            request,
            "wave-000-example",
            1,
            cfg,
            cast(ResultsStore, store),
            docker,
        )

    assert record.status == RunStatus.NEEDS_REVIEW
    assert record.failure_detail == FailureDetail.VERIFIER_FLAKE
    assert store.flagged
    assert store.flagged[0][0] == "wave-000-example"
    assert store.flagged[0][1] == "echo-roundtrip"
