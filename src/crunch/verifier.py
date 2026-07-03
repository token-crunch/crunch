"""Hidden-test verifier execution in a fresh container."""

from __future__ import annotations

import json
import shutil
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

from crunch.dockerio import DockerClient, DockerRunResult, Mount
from crunch.errors import VerifierError
from crunch.taskspec import Task


@dataclass(frozen=True, slots=True)
class VerifierResult:
    passed: bool
    score: float
    flaky: bool
    exit_code: int


@dataclass(frozen=True, slots=True)
class _RunOutcome:
    passed: bool
    score: float
    exit_code: int


def run_verifier(
    task: Task,
    workspace: Path,
    docker: DockerClient,
    task_image: str,
    out_dir: Path,
    *,
    recheck_on_fail: bool = True,
) -> VerifierResult:
    """Run hidden tests against a copy of the agent workspace."""
    out_dir.mkdir(parents=True, exist_ok=True)
    scratch = _snapshot_workspace(workspace)

    try:
        first = _run_once(task, scratch, docker, task_image, out_dir, run_label="r1")
        flaky = False
        if not first.passed and recheck_on_fail:
            second = _run_once(task, scratch, docker, task_image, out_dir, run_label="r2")
            if second.passed != first.passed:
                flaky = True
        return VerifierResult(
            passed=first.passed,
            score=first.score,
            flaky=flaky,
            exit_code=first.exit_code,
        )
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _snapshot_workspace(workspace: Path) -> Path:
    scratch = Path(tempfile.mkdtemp(prefix="crunch-verifier-"))
    shutil.copytree(workspace, scratch, dirs_exist_ok=True)
    return scratch


def _run_once(
    task: Task,
    workspace: Path,
    docker: DockerClient,
    task_image: str,
    out_dir: Path,
    *,
    run_label: str,
) -> _RunOutcome:
    run_dir = out_dir / run_label
    run_dir.mkdir(parents=True, exist_ok=True)
    verifier_out = out_dir / "out"
    verifier_out.mkdir(parents=True, exist_ok=True)

    verifier_dir = task.verifier.entrypoint.parent
    stdout_path = run_dir / "stdout.log"
    stderr_path = run_dir / "stderr.log"
    result_path = run_dir / "result.json"
    container_name = f"crunch-verifier-{run_label}-{uuid.uuid4().hex[:8]}"

    run_result = docker.run_container(
        task_image,
        ["bash", "/verifier/verify.sh"],
        name=container_name,
        mounts=[
            Mount(source=workspace, target="/workspace", read_only=False),
            Mount(source=verifier_dir, target="/verifier", read_only=True),
            Mount(source=verifier_out, target="/verifier-out", read_only=False),
        ],
        network=None,
        timeout_seconds=task.verifier.timeout_seconds,
        stdout_path=stdout_path,
        stderr_path=stderr_path,
    )

    outcome = _interpret_result(task, run_result, verifier_out)
    result_path.write_text(
        json.dumps(
            {
                "passed": outcome.passed,
                "score": outcome.score,
                "exit_code": outcome.exit_code,
                "timed_out": run_result.timed_out,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    return outcome


def _interpret_result(
    task: Task, run_result: DockerRunResult, verifier_out: Path
) -> _RunOutcome:
    if run_result.timed_out:
        raise VerifierError("verifier timed out")
    if run_result.exit_code not in (0, 1):
        raise VerifierError(f"verifier exited with code {run_result.exit_code}")

    passed = run_result.exit_code == 0
    if task.verifier.partial_credit:
        score = _read_partial_score(verifier_out)
    else:
        score = 1.0 if passed else 0.0

    return _RunOutcome(passed=passed, score=score, exit_code=run_result.exit_code)


def _read_partial_score(verifier_out: Path) -> float:
    score_path = verifier_out / "score.txt"
    if not score_path.is_file():
        raise VerifierError("partial credit enabled but score.txt is missing")
    try:
        score = float(score_path.read_text(encoding="utf-8").strip())
    except ValueError as exc:
        raise VerifierError("score.txt is not a valid float") from exc
    if not 0.0 <= score <= 1.0:
        raise VerifierError(f"score {score} is outside [0.0, 1.0]")
    return score
