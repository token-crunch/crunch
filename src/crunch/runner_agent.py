"""Agent-container execution helpers for the run orchestrator."""

from __future__ import annotations

import json
import shutil
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from crunch.agents.base import AgentAdapter
from crunch.config import HarnessConfig
from crunch.contextinject import inject_context
from crunch.dockerio import DockerClient, DockerRunResult, Mount
from crunch.limitwatch import LimitWatcher
from crunch.models import EventKind, FailureDetail, Trajectory, TranscriptEvent
from crunch.proxy import ProxyHandle, start_proxy, stop_proxy
from crunch.redact import Redactor
from crunch.runner_images import ensure_combined_image, ensure_task_image
from crunch.runner_types import AgentPhase, RunRequest
from crunch.trajectory import write_transcript
from crunch.workspace import archive_workspace, compute_diff, materialize_workspace

_STREAM_TYPE_TO_KIND: dict[str, EventKind] = {
    "system": EventKind.SYSTEM,
    "user": EventKind.USER_MESSAGE,
    "user_message": EventKind.USER_MESSAGE,
    "assistant": EventKind.ASSISTANT_MESSAGE,
    "assistant_message": EventKind.ASSISTANT_MESSAGE,
    "tool_use": EventKind.TOOL_CALL,
    "tool_call": EventKind.TOOL_CALL,
    "tool_result": EventKind.TOOL_RESULT,
    "result": EventKind.RESULT,
}


@dataclass
class _StreamState:
    seq: int = 0
    stdout_offset: int = 0
    limit_breach: FailureDetail | None = None
    trajectory_parseable: bool = False
    timed_out: bool = False


def _prepare_workspace(
    request: RunRequest,
    cfg: HarnessConfig,
    adapter: AgentAdapter,
    workspace: Path,
    prompt_dest: Path,
    docker: DockerClient,
) -> tuple[str, str]:
    materialize_workspace(request.task, workspace, cfg.git_cache_dir)
    inject_context(request.task, request.strategy, workspace, adapter)
    shutil.copy2(request.task.prompt_file, prompt_dest)
    task_image = ensure_task_image(request.task, docker)
    combined_image = ensure_combined_image(task_image, adapter, docker)
    return task_image, combined_image


def _proxy_network_env(
    request: RunRequest,
    adapter: AgentAdapter,
    run_id: str,
    docker: DockerClient,
    run_dir: Path,
) -> tuple[ProxyHandle | None, str | None, dict[str, str]]:
    env = dict(adapter.env(request.model))
    if not request.agent_config.api_endpoints:
        return None, None, env
    proxy_handle = start_proxy(
        run_id,
        request.agent_config.api_endpoints,
        docker,
        run_dir / "proxy",
    )
    env["HTTP_PROXY"] = proxy_handle.proxy_url
    env["HTTPS_PROXY"] = proxy_handle.proxy_url
    env["NO_PROXY"] = ""
    return proxy_handle, proxy_handle.network, env


def _agent_teardown(
    proxy_handle: ProxyHandle | None,
    docker: DockerClient,
    agent_name: str,
) -> None:
    if proxy_handle is not None:
        stop_proxy(proxy_handle, docker)
    docker.remove_container(agent_name)


def _run_agent_attempt(
    request: RunRequest,
    cfg: HarnessConfig,
    docker: DockerClient,
    adapter: AgentAdapter,
    workspace: Path,
    prompt_dest: Path,
    raw_dir: Path,
    agent_name: str,
    run_id: str,
    run_dir: Path,
    sleep: Callable[[float], None],
) -> tuple[str, str, DockerRunResult, FailureDetail | None, bool, ProxyHandle | None]:
    task_image, combined_image = _prepare_workspace(
        request,
        cfg,
        adapter,
        workspace,
        prompt_dest,
        docker,
    )
    proxy_handle, network, env = _proxy_network_env(
        request,
        adapter,
        run_id,
        docker,
        run_dir,
    )
    run_result, limit_breach, trajectory_parseable = invoke_agent_container(
        request,
        cfg,
        docker,
        adapter,
        combined_image,
        workspace,
        prompt_dest,
        raw_dir,
        agent_name,
        network=network,
        env=env,
        sleep=sleep,
    )
    return task_image, combined_image, run_result, limit_breach, trajectory_parseable, proxy_handle


def run_agent_phase(
    request: RunRequest,
    cfg: HarnessConfig,
    docker: DockerClient,
    adapter: AgentAdapter,
    run_dir: Path,
    run_id: str,
    sleep: Callable[[float], None],
) -> AgentPhase:
    """Materialize workspace, run the agent container, and return phase metadata."""
    workspace = run_dir / "workspace"
    prompt_dest = run_dir / "prompt.md"
    raw_dir = run_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    agent_name = f"crunch-agent-{run_id}"
    proxy_handle: ProxyHandle | None = None

    task_image = ""
    combined_image = ""
    run_result = DockerRunResult(exit_code=0, timed_out=False, duration_seconds=0.0)
    limit_breach: FailureDetail | None = None
    trajectory_parseable = False

    try:
        (
            task_image,
            combined_image,
            run_result,
            limit_breach,
            trajectory_parseable,
            proxy_handle,
        ) = _run_agent_attempt(
            request,
            cfg,
            docker,
            adapter,
            workspace,
            prompt_dest,
            raw_dir,
            agent_name,
            run_id,
            run_dir,
            sleep,
        )
    finally:
        _agent_teardown(proxy_handle, docker, agent_name)

    return AgentPhase(
        task_image=task_image,
        combined_image=combined_image,
        run_result=run_result,
        limit_breach=limit_breach,
        trajectory_parseable=trajectory_parseable,
    )


def invoke_agent_container(
    request: RunRequest,
    cfg: HarnessConfig,
    docker: DockerClient,
    adapter: AgentAdapter,
    combined_image: str,
    workspace: Path,
    prompt_dest: Path,
    raw_dir: Path,
    agent_name: str,
    *,
    network: str | None,
    env: Mapping[str, str],
    sleep: Callable[[float], None],
) -> tuple[DockerRunResult, FailureDetail | None, bool]:
    """Start the agent container detached and watch streamed stdout for limits."""
    stdout_path = raw_dir / "agent-stdout.log"
    stderr_path = raw_dir / "agent-stderr.log"
    stdout_path.parent.mkdir(parents=True, exist_ok=True)
    stdout_path.write_text("", encoding="utf-8")
    stderr_path.write_bytes(b"")

    def kill_agent() -> None:
        docker.kill_container(agent_name)

    watcher = LimitWatcher(request.limits, kill_agent)
    started = time.monotonic()
    state = _StreamState()

    _start_agent_container(
        docker,
        combined_image,
        adapter,
        request,
        agent_name,
        workspace,
        prompt_dest,
        env,
        network,
        cfg,
        stdout_path,
        stderr_path,
    )
    watch_agent_stream(
        docker,
        agent_name,
        stdout_path,
        watcher,
        started + request.limits.wall_clock_seconds,
        kill_agent,
        sleep,
        state,
    )
    return _agent_container_result(started, state, watcher)


def _start_agent_container(
    docker: DockerClient,
    combined_image: str,
    adapter: AgentAdapter,
    request: RunRequest,
    agent_name: str,
    workspace: Path,
    prompt_dest: Path,
    env: Mapping[str, str],
    network: str | None,
    cfg: HarnessConfig,
    stdout_path: Path,
    stderr_path: Path,
) -> None:
    docker.run_container(
        combined_image,
        adapter.build_command("/crunch/prompt.md", request.model, request.limits),
        name=agent_name,
        mounts=[
            Mount(source=workspace, target="/workspace", read_only=False),
            Mount(source=prompt_dest, target="/crunch/prompt.md", read_only=True),
        ],
        env=env,
        network=network,
        workdir="/workspace",
        memory=cfg.docker_memory,
        cpus=cfg.docker_cpus,
        pids_limit=cfg.docker_pids_limit,
        stdout_path=stdout_path,
        stderr_path=stderr_path,
        detach=True,
    )


def _agent_container_result(
    started: float,
    state: _StreamState,
    watcher: LimitWatcher,
) -> tuple[DockerRunResult, FailureDetail | None, bool]:
    duration_seconds = time.monotonic() - started
    if state.timed_out:
        return (
            DockerRunResult(exit_code=-1, timed_out=True, duration_seconds=duration_seconds),
            state.limit_breach,
            state.trajectory_parseable,
        )

    exit_code = 0 if watcher.breached is None else -1
    return (
        DockerRunResult(
            exit_code=exit_code,
            timed_out=False,
            duration_seconds=duration_seconds,
        ),
        watcher.breached,
        state.trajectory_parseable,
    )


def _ingest_agent_stdout(
    docker: DockerClient,
    agent_name: str,
    stdout_path: Path,
    watcher: LimitWatcher,
    state: _StreamState,
) -> None:
    logs = docker.container_logs(agent_name)
    if logs:
        stdout_path.write_text(logs, encoding="utf-8")
    stdout_text = stdout_path.read_text(encoding="utf-8") if stdout_path.exists() else ""
    new_text = stdout_text[state.stdout_offset :]
    state.stdout_offset = len(stdout_text)
    for line in new_text.splitlines():
        event = parse_stream_line(line, state.seq)
        if event is None:
            continue
        state.seq += 1
        state.trajectory_parseable = True
        watcher.observe(event)
        if watcher.breached is not None:
            state.limit_breach = watcher.breached


def watch_agent_stream(
    docker: DockerClient,
    agent_name: str,
    stdout_path: Path,
    watcher: LimitWatcher,
    deadline: float,
    kill_agent: Callable[[], None],
    sleep: Callable[[float], None],
    state: _StreamState,
) -> None:
    while docker.container_running(agent_name):
        if time.monotonic() >= deadline:
            kill_agent()
            state.timed_out = True
            return

        _ingest_agent_stdout(docker, agent_name, stdout_path, watcher, state)
        sleep(0.05)

    _ingest_agent_stdout(docker, agent_name, stdout_path, watcher, state)


def parse_stream_line(line: str, seq: int) -> TranscriptEvent | None:
    stripped = line.strip()
    if not stripped:
        return None
    try:
        parsed: object = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    raw = cast(dict[str, object], parsed)
    type_value = raw.get("type")
    if not isinstance(type_value, str):
        return None
    kind = _STREAM_TYPE_TO_KIND.get(type_value)
    if kind is None:
        return None
    tool_name_obj = raw.get("tool_name")
    tool_name = tool_name_obj if isinstance(tool_name_obj, str) else None
    return TranscriptEvent(
        seq=seq + 1,
        kind=kind,
        content=stripped,
        tool_name=tool_name,
        raw=raw,
    )


def capture_agent_outputs(
    request: RunRequest,
    adapter: AgentAdapter,
    run_dir: Path,
    cfg: HarnessConfig,
) -> Trajectory:
    raw_dir = run_dir / "raw"
    agent_stdout = raw_dir / "agent-stdout.log"
    agent_stderr = raw_dir / "agent-stderr.log"
    workspace = run_dir / "workspace"

    secret_values = list(adapter.env(request.model).values())
    redactor = Redactor(secret_values)
    redactor.redact_file(agent_stdout)
    redactor.redact_file(agent_stderr)

    trajectory = adapter.parse_transcript(agent_stdout)
    write_transcript(trajectory.events, run_dir / "transcript.jsonl", redactor)

    diff_text = compute_diff(workspace)
    (run_dir / "workspace.diff").write_text(diff_text, encoding="utf-8")
    if cfg.keep_workspace_tarball:
        archive_workspace(workspace, run_dir / "workspace.tar.gz")
    return trajectory
