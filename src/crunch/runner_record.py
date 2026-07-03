"""Run record construction and status resolution."""

from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path

from crunch import __version__
from crunch.dockerio import DockerClient, DockerRunResult
from crunch.errors import CrunchError, DockerError, VerifierError, WaveStateError
from crunch.models import (
    FailureDetail,
    RunKey,
    RunRecord,
    RunStatus,
    Trajectory,
    WaveStatus,
)
from crunch.runner_types import AgentPhase, RunRequest
from crunch.store import ResultsStore
from crunch.verifier import VerifierResult, run_verifier
from crunch.wave import verify_freeze

_API_ERROR_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"HTTP/?\s*5\d\d"),
    re.compile(r"(?i)rate.?limit"),
    re.compile(r"(?i)connection (reset|refused)"),
)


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


def run_key(request: RunRequest, wave_id: str) -> RunKey:
    return RunKey(
        wave_id=wave_id,
        task_id=request.task.task_id,
        agent=request.agent_config.name,
        model=request.model,
        context_strategy=request.strategy,
        run_index=request.run_index,
        harness_version=__version__,
    )


def require_frozen_wave(wave_dir: Path, store: ResultsStore, wave_id: str) -> None:
    status = store.get_wave_status(wave_id)
    if status != WaveStatus.FROZEN:
        raise WaveStateError(f"wave {wave_id!r} is not frozen (status={status.value})")
    if not verify_freeze(wave_dir):
        raise WaveStateError(f"wave {wave_id!r} freeze hash mismatch")


def resolve_run_status(
    *,
    agent_phase: AgentPhase,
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


def finalize_run(
    *,
    key: RunKey,
    attempt: int,
    run_id: str,
    run_dir: Path,
    runs_dir: Path,
    agent_phase: AgentPhase,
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
    write_meta_and_metrics(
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
    return build_run_record(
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


def infra_error_record(
    *,
    request: RunRequest,
    wave_id: str,
    attempt: int,
    run_dir: Path,
    rel_run_dir: str,
    exc: CrunchError,
) -> RunRecord:
    key = run_key(request, wave_id)
    run_dir.mkdir(parents=True, exist_ok=True)
    run_id = uuid.uuid4().hex
    started_at = utc_now()
    failure_detail = failure_detail_for_error(exc)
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
        finished_at=utc_now(),
    )


def failure_detail_for_error(exc: CrunchError) -> FailureDetail:
    if isinstance(exc, VerifierError):
        return FailureDetail.VERIFIER_ERROR
    if isinstance(exc, DockerError):
        return FailureDetail.CONTAINER_ERROR
    return FailureDetail.CONTAINER_ERROR


def write_meta_and_metrics(
    run_dir: Path,
    key: RunKey,
    attempt: int,
    status: RunStatus,
    failure_detail: FailureDetail | None,
    started_at: str,
    finished_at: str,
    agent_phase: AgentPhase,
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


def build_run_record(
    *,
    key: RunKey,
    attempt: int,
    run_id: str,
    rel_run_dir: str,
    agent_phase: AgentPhase,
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


def verifier_error_record(
    *,
    key: RunKey,
    attempt: int,
    run_id: str,
    run_dir: Path,
    runs_dir: Path,
    agent_phase: AgentPhase,
    trajectory: Trajectory,
    cost_usd: float,
    cost_source: str,
    started_at: str,
) -> RunRecord:
    return finalize_run(
        key=key,
        attempt=attempt,
        run_id=run_id,
        run_dir=run_dir,
        runs_dir=runs_dir,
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
        finished_at=utc_now(),
    )


def stderr_tail(run_dir: Path) -> str:
    stderr_path = run_dir / "raw" / "agent-stderr.log"
    if not stderr_path.is_file():
        return ""
    return stderr_path.read_text(encoding="utf-8")[-2000:]


def _persist_verified_attempt(
    *,
    wave_id: str,
    request: RunRequest,
    key: RunKey,
    attempt: int,
    run_id: str,
    run_dir: Path,
    runs_dir: Path,
    store: ResultsStore,
    agent_phase: AgentPhase,
    trajectory: Trajectory,
    verifier_result: VerifierResult,
    cost_usd: float,
    cost_source: str,
    started_at: str,
) -> RunRecord:
    status, failure_detail = resolve_run_status(
        agent_phase=agent_phase,
        verifier_result=verifier_result,
        cost_usd=cost_usd,
        budget_usd=request.limits.budget_usd,
        stderr_tail=stderr_tail(run_dir),
    )
    if verifier_result.flaky:
        store.flag_task(
            wave_id,
            request.task.task_id,
            f"verifier flake for run {run_id}",
        )

    record = finalize_run(
        key=key,
        attempt=attempt,
        run_id=run_id,
        run_dir=run_dir,
        runs_dir=runs_dir,
        agent_phase=agent_phase,
        trajectory=trajectory,
        verifier_result=verifier_result,
        status=status,
        failure_detail=failure_detail,
        cost_usd=cost_usd,
        cost_source=cost_source,
        started_at=started_at,
        finished_at=utc_now(),
    )
    store.insert_run(record)
    return record


def complete_attempt_record(
    *,
    request: RunRequest,
    wave_id: str,
    key: RunKey,
    attempt: int,
    run_id: str,
    run_dir: Path,
    runs_dir: Path,
    store: ResultsStore,
    agent_phase: AgentPhase,
    trajectory: Trajectory,
    cost_usd: float,
    cost_source: str,
    started_at: str,
    docker: DockerClient,
) -> RunRecord:
    try:
        verifier_result = run_verifier(
            request.task,
            run_dir / "workspace",
            docker,
            agent_phase.task_image,
            run_dir / "verifier",
        )
    except VerifierError:
        record = verifier_error_record(
            key=key,
            attempt=attempt,
            run_id=run_id,
            run_dir=run_dir,
            runs_dir=runs_dir,
            agent_phase=agent_phase,
            trajectory=trajectory,
            cost_usd=cost_usd,
            cost_source=cost_source,
            started_at=started_at,
        )
        store.insert_run(record)
        return record

    return _persist_verified_attempt(
        wave_id=wave_id,
        request=request,
        key=key,
        attempt=attempt,
        run_id=run_id,
        run_dir=run_dir,
        runs_dir=runs_dir,
        store=store,
        agent_phase=agent_phase,
        trajectory=trajectory,
        verifier_result=verifier_result,
        cost_usd=cost_usd,
        cost_source=cost_source,
        started_at=started_at,
    )


def utc_now() -> str:
    return datetime.now(UTC).isoformat()
