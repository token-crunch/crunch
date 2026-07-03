"""Run orchestration: materialize, agent container, verifier, and persistence."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from crunch import __version__
from crunch import workspace as workspace_mod
from crunch.agents.base import AgentAdapter, AgentConfig
from crunch.agents.registry import get_adapter
from crunch.config import HarnessConfig
from crunch.contextinject import inject_context
from crunch.dockerio import DockerClient, DockerRunResult, Mount
from crunch.errors import CrunchError, VerifierError, WaveStateError
from crunch.limitwatch import LimitWatcher
from crunch.models import (
    ContextStrategy,
    EventKind,
    FailureDetail,
    RunKey,
    RunLimits,
    RunRecord,
    RunStatus,
    Trajectory,
    TranscriptEvent,
    WaveStatus,
    model_slug,
)
from crunch.pricing import load_pricing, resolve_cost
from crunch.proxy import ProxyHandle, start_proxy, stop_proxy
from crunch.redact import Redactor
from crunch.store import ResultsStore
from crunch.taskspec import Task
from crunch.trajectory import write_transcript
from crunch.verifier import VerifierResult, run_verifier
from crunch.wave import verify_freeze

_API_ERROR_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"HTTP/?\s*5\d\d"),
    re.compile(r"(?i)rate.?limit"),
    re.compile(r"(?i)connection (reset|refused)"),
)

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


def _noop_sleep(_seconds: float) -> None:
    return None


@dataclass(frozen=True, slots=True)
class RunRequest:
    task: Task
    agent_config: AgentConfig
    model: str
    strategy: ContextStrategy
    run_index: int
    limits: RunLimits


@dataclass(frozen=True, slots=True)
class _AgentPhase:
    task_image: str
    combined_image: str
    run_result: DockerRunResult
    limit_breach: FailureDetail | None
    trajectory_parseable: bool


def run_dir_for(key: RunKey, attempt: int, runs_dir: Path) -> Path:
    """Return the absolute run directory path for a run key and attempt."""
    slug = model_slug(key.model)
    rel = (
        f"{key.wave_id}/{key.task_id}/{key.agent}__{slug}__{key.context_strategy.value}"
        f"/r{key.run_index}a{attempt}"
    )
    return runs_dir / rel


def ensure_task_image(task: Task, docker: DockerClient) -> str:
    """Build or pull the task environment image and return its tag or ref."""
    env = task.environment
    if env.dockerfile is not None:
        dockerfile_bytes = env.dockerfile.read_bytes()
        digest = hashlib.sha256(dockerfile_bytes).hexdigest()[:12]
        tag = f"crunch-task:{task.task_id}-{digest}"
        if not docker.image_exists(tag):
            docker.build_image(task.task_dir, tag, dockerfile=env.dockerfile)
        return tag
    if env.image is not None:
        if not docker.image_exists(env.image):
            docker.pull_image(env.image)
        return env.image
    raise CrunchError("task environment must specify dockerfile or image")


def ensure_combined_image(task_image: str, adapter: AgentAdapter, docker: DockerClient) -> str:
    """Build the combined task+agent image when missing and return its tag."""
    install_script = adapter.install_script()
    script_hash = hashlib.sha256(install_script.encode()).hexdigest()[:12]
    image_id = _task_image_id(task_image)
    tag = f"crunch-run:{image_id[:12]}-{adapter.config.name}-{script_hash}"
    if docker.image_exists(tag):
        return tag

    with tempfile.TemporaryDirectory(prefix="crunch-combined-") as tmp:
        build_dir = Path(tmp)
        (build_dir / "install-agent.sh").write_text(install_script, encoding="utf-8")
        dockerfile = (
            f"FROM {task_image}\n"
            "COPY install-agent.sh /opt/crunch/install-agent.sh\n"
            "RUN bash /opt/crunch/install-agent.sh && rm /opt/crunch/install-agent.sh\n"
        )
        (build_dir / "Dockerfile").write_text(dockerfile, encoding="utf-8")
        docker.build_image(build_dir, tag)
    return tag


def classify_failure(
    agent_exit: DockerRunResult,
    trajectory_parseable: bool,
    stderr_tail: str,
) -> tuple[RunStatus, FailureDetail | None]:
    """Map agent container exit conditions to status and failure detail."""
    if agent_exit.timed_out:
        return RunStatus.FAILED, FailureDetail.TIMEOUT

    for pattern in _API_ERROR_PATTERNS:
        if pattern.search(stderr_tail):
            return RunStatus.INFRA_ERROR, FailureDetail.API_ERROR

    if agent_exit.exit_code != 0:
        if trajectory_parseable:
            return RunStatus.FAILED, FailureDetail.AGENT_CRASH
        return RunStatus.INFRA_ERROR, FailureDetail.AGENT_CRASH

    return RunStatus.PASSED, None


def execute_run(
    request: RunRequest,
    wave_id: str,
    cfg: HarnessConfig,
    store: ResultsStore,
    docker: DockerClient,
    sleep: Callable[[float], None],
) -> RunRecord:
    """Execute a run with infra retries and exponential backoff."""
    key = _run_key(request, wave_id)
    final_record: RunRecord | None = None
    max_attempts = 1 + cfg.max_infra_retries

    for retry_index in range(max_attempts):
        attempt = store.next_attempt(key)
        try:
            final_record = execute_attempt(
                request,
                wave_id,
                attempt,
                cfg,
                store,
                docker,
                sleep=sleep,
            )
        except CrunchError as exc:
            final_record = _infra_error_record(
                request=request,
                wave_id=wave_id,
                attempt=attempt,
                cfg=cfg,
                exc=exc,
            )
            store.insert_run(final_record)
        else:
            if final_record.status != RunStatus.INFRA_ERROR:
                return final_record

        if retry_index < max_attempts - 1:
            sleep(cfg.backoff_seconds * (2**retry_index))

    assert final_record is not None
    return final_record


def execute_attempt(
    request: RunRequest,
    wave_id: str,
    attempt: int,
    cfg: HarnessConfig,
    store: ResultsStore,
    docker: DockerClient,
    sleep: Callable[[float], None] = _noop_sleep,
) -> RunRecord:
    """Run one attempt end-to-end and persist the result."""
    wave_dir = cfg.waves_dir / wave_id
    _require_frozen_wave(wave_dir, store, wave_id)

    key = _run_key(request, wave_id)
    run_dir = run_dir_for(key, attempt, cfg.runs_dir)
    run_dir.mkdir(parents=True, exist_ok=True)

    run_id = uuid.uuid4().hex
    adapter = get_adapter(request.agent_config)
    started_at = _utc_now()
    pricing_table = load_pricing(cfg.pricing_file)

    agent_phase = _run_agent_phase(
        request,
        cfg,
        docker,
        adapter,
        run_dir,
        run_id,
        sleep=sleep,
    )
    trajectory = _capture_agent_outputs(request, adapter, run_dir, cfg)
    cost_usd, cost_source = resolve_cost(trajectory, request.model, pricing_table)

    try:
        verifier_result = run_verifier(
            request.task,
            run_dir / "workspace",
            docker,
            agent_phase.task_image,
            run_dir / "verifier",
        )
    except VerifierError:
        finished_at = _utc_now()
        record = _finalize_run(
            key=key,
            attempt=attempt,
            run_id=run_id,
            run_dir=run_dir,
            runs_dir=cfg.runs_dir,
            agent_phase=agent_phase,
            trajectory=trajectory,
            verifier_result=VerifierResult(
                passed=False,
                score=0.0,
                flaky=False,
                exit_code=-1,
            ),
            status=RunStatus.INFRA_ERROR,
            failure_detail=FailureDetail.VERIFIER_ERROR,
            cost_usd=cost_usd,
            cost_source=cost_source,
            started_at=started_at,
            finished_at=finished_at,
        )
        store.insert_run(record)
        return record

    stderr_tail = (run_dir / "raw" / "agent-stderr.log").read_text(encoding="utf-8")[-2000:]
    status, failure_detail = _resolve_run_status(
        agent_phase=agent_phase,
        verifier_result=verifier_result,
        cost_usd=cost_usd,
        budget_usd=request.limits.budget_usd,
        stderr_tail=stderr_tail,
    )

    if verifier_result.flaky:
        store.flag_task(
            wave_id,
            request.task.task_id,
            f"verifier flake for run {run_id}",
        )

    finished_at = _utc_now()
    record = _finalize_run(
        key=key,
        attempt=attempt,
        run_id=run_id,
        run_dir=run_dir,
        runs_dir=cfg.runs_dir,
        agent_phase=agent_phase,
        trajectory=trajectory,
        verifier_result=verifier_result,
        status=status,
        failure_detail=failure_detail,
        cost_usd=cost_usd,
        cost_source=cost_source,
        started_at=started_at,
        finished_at=finished_at,
    )
    store.insert_run(record)
    return record


def _run_agent_phase(
    request: RunRequest,
    cfg: HarnessConfig,
    docker: DockerClient,
    adapter: AgentAdapter,
    run_dir: Path,
    run_id: str,
    sleep: Callable[[float], None],
) -> _AgentPhase:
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
        workspace_mod.materialize_workspace(request.task, workspace, cfg.git_cache_dir)
        inject_context(request.task, request.strategy, workspace, adapter)
        shutil.copy2(request.task.prompt_file, prompt_dest)
        task_image = ensure_task_image(request.task, docker)
        combined_image = ensure_combined_image(task_image, adapter, docker)

        network: str | None = None
        env = dict(adapter.env(request.model))
        if request.agent_config.api_endpoints:
            proxy_handle = start_proxy(
                run_id,
                request.agent_config.api_endpoints,
                docker,
                run_dir / "proxy",
            )
            network = proxy_handle.network
            env["HTTP_PROXY"] = proxy_handle.proxy_url
            env["HTTPS_PROXY"] = proxy_handle.proxy_url
            env["NO_PROXY"] = ""

        run_result, limit_breach, trajectory_parseable = _invoke_agent_container(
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
    except CrunchError:
        raise
    finally:
        if proxy_handle is not None:
            stop_proxy(proxy_handle, docker)
        docker.remove_container(agent_name)

    return _AgentPhase(
        task_image=task_image,
        combined_image=combined_image,
        run_result=run_result,
        limit_breach=limit_breach,
        trajectory_parseable=trajectory_parseable,
    )


def _invoke_agent_container(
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
    stdout_path = raw_dir / "agent-stdout.log"
    stderr_path = raw_dir / "agent-stderr.log"
    stdout_path.parent.mkdir(parents=True, exist_ok=True)
    stdout_path.write_text("", encoding="utf-8")
    stderr_path.write_bytes(b"")

    limit_breach: FailureDetail | None = None
    trajectory_parseable = False
    seq = 0
    stdout_offset = 0

    def kill_agent() -> None:
        docker.kill_container(agent_name)

    watcher = LimitWatcher(request.limits, kill_agent)

    started = time.monotonic()
    deadline = started + request.limits.wall_clock_seconds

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
        detach=True,
    )

    timed_out = False
    while docker.container_running(agent_name):
        if time.monotonic() >= deadline:
            kill_agent()
            timed_out = True
            break

        stdout_text = stdout_path.read_text(encoding="utf-8") if stdout_path.exists() else ""
        new_text = stdout_text[stdout_offset:]
        stdout_offset = len(stdout_text)
        for line in new_text.splitlines():
            event = _parse_stream_line(line, seq)
            if event is None:
                continue
            seq += 1
            trajectory_parseable = True
            watcher.observe(event)
            if watcher.breached is not None:
                limit_breach = watcher.breached

        sleep(0.05)

    duration_seconds = time.monotonic() - started
    if timed_out:
        return (
            DockerRunResult(exit_code=-1, timed_out=True, duration_seconds=duration_seconds),
            limit_breach,
            trajectory_parseable,
        )

    exit_code = 0 if limit_breach is None else -1
    return (
        DockerRunResult(
            exit_code=exit_code,
            timed_out=False,
            duration_seconds=duration_seconds,
        ),
        limit_breach,
        trajectory_parseable,
    )


def _parse_stream_line(line: str, seq: int) -> TranscriptEvent | None:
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


def _capture_agent_outputs(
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

    diff_text = workspace_mod.compute_diff(workspace)
    (run_dir / "workspace.diff").write_text(diff_text, encoding="utf-8")
    if cfg.keep_workspace_tarball:
        workspace_mod.archive_workspace(workspace, run_dir / "workspace.tar.gz")
    return trajectory


def _resolve_run_status(
    *,
    agent_phase: _AgentPhase,
    verifier_result: VerifierResult,
    cost_usd: float,
    budget_usd: float,
    stderr_tail: str,
) -> tuple[RunStatus, FailureDetail | None]:
    if verifier_result.flaky:
        return RunStatus.NEEDS_REVIEW, FailureDetail.VERIFIER_FLAKE

    if verifier_result.passed:
        return RunStatus.PASSED, None

    if agent_phase.limit_breach is not None:
        return RunStatus.FAILED, agent_phase.limit_breach

    if cost_usd > budget_usd:
        return RunStatus.FAILED, FailureDetail.BUDGET_EXCEEDED

    agent_status, agent_detail = classify_failure(
        agent_phase.run_result,
        agent_phase.trajectory_parseable,
        stderr_tail,
    )
    if agent_status == RunStatus.INFRA_ERROR:
        return agent_status, agent_detail
    if agent_detail in {
        FailureDetail.TIMEOUT,
        FailureDetail.AGENT_CRASH,
    }:
        return agent_status, agent_detail

    return RunStatus.FAILED, FailureDetail.VERIFIER_FAILED


def _finalize_run(
    *,
    key: RunKey,
    attempt: int,
    run_id: str,
    run_dir: Path,
    runs_dir: Path,
    agent_phase: _AgentPhase,
    trajectory: Trajectory,
    verifier_result: VerifierResult,
    status: RunStatus,
    failure_detail: FailureDetail | None,
    cost_usd: float,
    cost_source: str,
    started_at: str,
    finished_at: str,
) -> RunRecord:
    rel_run_dir = str(run_dir.relative_to(runs_dir))
    _write_meta_and_metrics(
        run_dir,
        key,
        attempt,
        status,
        failure_detail,
        started_at,
        finished_at,
        agent_phase,
        trajectory,
        verifier_result,
        cost_usd,
        cost_source,
    )
    return _build_run_record(
        key=key,
        attempt=attempt,
        run_id=run_id,
        rel_run_dir=rel_run_dir,
        agent_phase=agent_phase,
        trajectory=trajectory,
        verifier_result=verifier_result,
        status=status,
        failure_detail=failure_detail,
        cost_usd=cost_usd,
        cost_source=cost_source,
        started_at=started_at,
        finished_at=finished_at,
    )


def _infra_error_record(
    *,
    request: RunRequest,
    wave_id: str,
    attempt: int,
    cfg: HarnessConfig,
    exc: CrunchError,
) -> RunRecord:
    key = _run_key(request, wave_id)
    run_dir = run_dir_for(key, attempt, cfg.runs_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    run_id = uuid.uuid4().hex
    started_at = _utc_now()
    failure_detail = _failure_detail_for_error(exc)
    rel_run_dir = str(run_dir.relative_to(cfg.runs_dir))
    return RunRecord(
        run_id=run_id,
        wave_id=key.wave_id,
        task_id=key.task_id,
        agent=key.agent,
        model=key.model,
        context_strategy=key.context_strategy,
        run_index=key.run_index,
        attempt=attempt,
        harness_version=key.harness_version,
        status=RunStatus.INFRA_ERROR,
        failure_detail=failure_detail,
        score=None,
        input_tokens=None,
        output_tokens=None,
        cache_read_tokens=None,
        cache_write_tokens=None,
        cost_usd=None,
        cost_source=None,
        wall_seconds=None,
        turns=None,
        run_dir=rel_run_dir,
        started_at=started_at,
        finished_at=_utc_now(),
    )


def _failure_detail_for_error(exc: CrunchError) -> FailureDetail:
    from crunch.errors import DockerError, VerifierError

    if isinstance(exc, VerifierError):
        return FailureDetail.VERIFIER_ERROR
    if isinstance(exc, DockerError):
        return FailureDetail.CONTAINER_ERROR
    return FailureDetail.CONTAINER_ERROR


def _write_meta_and_metrics(
    run_dir: Path,
    key: RunKey,
    attempt: int,
    status: RunStatus,
    failure_detail: FailureDetail | None,
    started_at: str,
    finished_at: str,
    agent_phase: _AgentPhase,
    trajectory: Trajectory,
    verifier_result: VerifierResult,
    cost_usd: float | None,
    cost_source: str | None,
) -> None:
    meta = {
        "wave_id": key.wave_id,
        "task_id": key.task_id,
        "agent": key.agent,
        "model": key.model,
        "context_strategy": key.context_strategy.value,
        "run_index": key.run_index,
        "harness_version": key.harness_version,
        "attempt": attempt,
        "status": status.value,
        "failure_detail": None if failure_detail is None else failure_detail.value,
        "started_at": started_at,
        "finished_at": finished_at,
        "task_image": agent_phase.task_image,
        "combined_image": agent_phase.combined_image,
        "transcript_schema": 1,
        "usage_complete": trajectory.usage.complete,
    }
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    metrics = {
        "input_tokens": trajectory.usage.input_tokens,
        "output_tokens": trajectory.usage.output_tokens,
        "cache_read_tokens": trajectory.usage.cache_read_tokens,
        "cache_write_tokens": trajectory.usage.cache_write_tokens,
        "cost_usd": cost_usd,
        "cost_source": cost_source,
        "wall_seconds": agent_phase.run_result.duration_seconds,
        "turns": trajectory.turns,
        "score": verifier_result.score,
    }
    (run_dir / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")


def _build_run_record(
    *,
    key: RunKey,
    attempt: int,
    run_id: str,
    rel_run_dir: str,
    agent_phase: _AgentPhase,
    trajectory: Trajectory,
    verifier_result: VerifierResult,
    status: RunStatus,
    failure_detail: FailureDetail | None,
    cost_usd: float | None,
    cost_source: str | None,
    started_at: str,
    finished_at: str,
) -> RunRecord:
    return RunRecord(
        run_id=run_id,
        wave_id=key.wave_id,
        task_id=key.task_id,
        agent=key.agent,
        model=key.model,
        context_strategy=key.context_strategy,
        run_index=key.run_index,
        attempt=attempt,
        harness_version=key.harness_version,
        status=status,
        failure_detail=failure_detail,
        score=verifier_result.score,
        input_tokens=trajectory.usage.input_tokens,
        output_tokens=trajectory.usage.output_tokens,
        cache_read_tokens=trajectory.usage.cache_read_tokens,
        cache_write_tokens=trajectory.usage.cache_write_tokens,
        cost_usd=cost_usd,
        cost_source=cost_source,
        wall_seconds=agent_phase.run_result.duration_seconds,
        turns=trajectory.turns,
        run_dir=rel_run_dir,
        started_at=started_at,
        finished_at=finished_at,
    )


def _run_key(request: RunRequest, wave_id: str) -> RunKey:
    return RunKey(
        wave_id=wave_id,
        task_id=request.task.task_id,
        agent=request.agent_config.name,
        model=request.model,
        context_strategy=request.strategy,
        run_index=request.run_index,
        harness_version=__version__,
    )


def _require_frozen_wave(wave_dir: Path, store: ResultsStore, wave_id: str) -> None:
    status = store.get_wave_status(wave_id)
    if status != WaveStatus.FROZEN:
        raise WaveStateError(f"wave {wave_id!r} is not frozen (status={status.value})")
    if not verify_freeze(wave_dir):
        raise WaveStateError(f"wave {wave_id!r} freeze hash mismatch")


def _task_image_id(task_image: str) -> str:
    if task_image.startswith("crunch-task:"):
        return task_image.removeprefix("crunch-task:")
    return hashlib.sha256(task_image.encode()).hexdigest()[:12]


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()
