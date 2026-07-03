"""Retry, taxonomy, and flake-handling tests for the run orchestrator."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import cast
from unittest.mock import patch

import pytest

from crunch.dockerio import DockerRunResult
from crunch.errors import DockerError
from crunch.models import FailureDetail, RunRecord, RunStatus, TokenUsage, Trajectory
from crunch.runner import classify_failure, execute_attempt, execute_run
from crunch.runner_agent import AgentPhase
from crunch.store import ResultsStore
from crunch.verifier import VerifierResult
from test_runner import (
    FakeDockerClient,
    RecordingStore,
    frozen_example_wave,
    harness_config,
    run_request,
)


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
    frozen_example_wave(tmp_path)
    cfg = harness_config(tmp_path)
    request = run_request(cfg.waves_dir / "wave-000-example")
    store = RecordingStore()
    docker = FakeDockerClient()
    agent_phase = AgentPhase(
        task_image="task",
        combined_image="combined",
        run_result=DockerRunResult(exit_code=-1, timed_out=True, duration_seconds=1.0),
        limit_breach=None,
        trajectory_parseable=True,
    )
    trajectory = Trajectory(
        events=(),
        usage=TokenUsage(1, 1, 0, 0, complete=True),
        reported_cost_usd=0.0,
        turns=1,
    )

    with (
        patch("crunch.runner_agent.run_agent_phase", return_value=agent_phase),
        patch("crunch.runner_agent.capture_agent_outputs", return_value=trajectory),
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
            cast(ResultsStore, store),
            docker,
        )

    assert record.status == RunStatus.PASSED
    assert record.failure_detail is None


def test_retry_records_all_attempts(tmp_path: Path) -> None:
    frozen_example_wave(tmp_path)
    cfg = harness_config(tmp_path)
    request = run_request(cfg.waves_dir / "wave-000-example")
    store = RecordingStore()
    docker = FakeDockerClient()
    sleeps: list[float] = []
    failures = {"count": 0}
    original_run = FakeDockerClient.run_container

    def flaky_run(
        self: FakeDockerClient,
        image: str,
        command: Sequence[str],
        /,
        **kwargs: object,
    ) -> DockerRunResult:
        failures["count"] += 1
        if failures["count"] <= 2:
            raise DockerError("transient docker failure")
        return original_run(self, image, command, **kwargs)  # pyright: ignore[reportArgumentType]  # test double forwards kwargs loosely

    docker.run_container = flaky_run.__get__(docker, FakeDockerClient)  # pyright: ignore[reportAttributeAccessIssue]  # bind patched method on test double

    with (
        patch("crunch.runner_agent.inject_context"),
        patch(
            "crunch.runner_record.run_verifier",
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
    statuses = [cast(RunRecord, row).status for row in store.inserted]
    assert statuses[:2] == [RunStatus.INFRA_ERROR, RunStatus.INFRA_ERROR]
    assert record.status == RunStatus.PASSED
    assert sleeps == [30.0, 60.0]


def test_exhausted_retries_returns_infra_error(tmp_path: Path) -> None:
    frozen_example_wave(tmp_path)
    cfg = harness_config(tmp_path)
    request = run_request(cfg.waves_dir / "wave-000-example")
    store = RecordingStore()
    docker = FakeDockerClient()
    docker.run_container_raises = DockerError("persistent failure")

    with patch("crunch.runner_agent.inject_context"):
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
    frozen_example_wave(tmp_path)
    cfg = harness_config(tmp_path)
    request = run_request(cfg.waves_dir / "wave-000-example")
    store = RecordingStore()
    docker = FakeDockerClient()

    with (
        patch("crunch.runner_agent.inject_context"),
        patch(
            "crunch.runner_record.run_verifier",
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
