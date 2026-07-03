"""Run orchestration: materialize, agent container, verifier, and persistence."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from pathlib import Path

from crunch.agents.registry import get_adapter
from crunch.config import HarnessConfig
from crunch.dockerio import DockerClient
from crunch.errors import CrunchError
from crunch.models import RunKey, RunRecord, RunStatus, model_slug
from crunch.pricing import load_pricing, resolve_cost
from crunch.runner_agent import capture_agent_outputs, run_agent_phase
from crunch.runner_images import ensure_combined_image, ensure_task_image
from crunch.runner_record import (
    classify_failure,
    complete_attempt_record,
    infra_error_record,
    require_frozen_wave,
    run_key,
    utc_now,
)
from crunch.runner_types import RunRequest
from crunch.store import ResultsStore

__all__ = [
    "RunRequest",
    "classify_failure",
    "ensure_combined_image",
    "ensure_task_image",
    "execute_attempt",
    "execute_run",
    "run_dir_for",
]


def _noop_sleep(_seconds: float) -> None:
    return None


def run_dir_for(key: RunKey, attempt: int, runs_dir: Path) -> Path:
    """Return the absolute run directory path for a run key and attempt."""
    slug = model_slug(key.model)
    rel = (
        f"{key.wave_id}/{key.task_id}/{key.agent}__{slug}__{key.context_strategy.value}"
        f"/r{key.run_index}a{attempt}"
    )
    return runs_dir / rel


def execute_run(
    request: RunRequest,
    wave_id: str,
    cfg: HarnessConfig,
    store: ResultsStore,
    docker: DockerClient,
    sleep: Callable[[float], None],
) -> RunRecord:
    """Execute a run with infra retries and exponential backoff."""
    key = run_key(request, wave_id)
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
            run_dir = run_dir_for(key, attempt, cfg.runs_dir)
            final_record = infra_error_record(
                request=request,
                wave_id=wave_id,
                attempt=attempt,
                run_dir=run_dir,
                rel_run_dir=str(run_dir.relative_to(cfg.runs_dir)),
                exc=exc,
            )
            store.insert_run(final_record)
        else:
            if final_record.status != RunStatus.INFRA_ERROR:
                return final_record

        if retry_index < max_attempts - 1:
            sleep(cfg.backoff_seconds * (2**retry_index))

    if final_record is None:
        msg = "execute_run finished without a final record"
        raise CrunchError(msg)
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
    require_frozen_wave(wave_dir, store, wave_id)

    key = run_key(request, wave_id)
    run_dir = run_dir_for(key, attempt, cfg.runs_dir)
    run_dir.mkdir(parents=True, exist_ok=True)

    run_id = uuid.uuid4().hex
    adapter = get_adapter(request.agent_config)
    started_at = utc_now()
    pricing_table = load_pricing(cfg.pricing_file)

    agent_phase = run_agent_phase(
        request,
        cfg,
        docker,
        adapter,
        run_dir,
        run_id,
        sleep=sleep,
    )
    trajectory = capture_agent_outputs(request, adapter, run_dir, cfg)
    cost_usd, cost_source = resolve_cost(trajectory, request.model, pricing_table)

    return complete_attempt_record(
        request=request,
        wave_id=wave_id,
        key=key,
        attempt=attempt,
        run_id=run_id,
        run_dir=run_dir,
        runs_dir=cfg.runs_dir,
        store=store,
        agent_phase=agent_phase,
        trajectory=trajectory,
        cost_usd=cost_usd,
        cost_source=cost_source,
        started_at=started_at,
        docker=docker,
    )
