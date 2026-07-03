"""Tests for the verifier runner."""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest

from crunch.dockerio import DockerClient, DockerRunResult, Mount
from crunch.errors import VerifierError
from crunch.taskspec import Task, VerifierSpec, load_task
from crunch.verifier import VerifierResult, run_verifier
from crunch.workspace import materialize_workspace

FIXTURES = Path(__file__).parent / "fixtures" / "tasks"
VALID = FIXTURES / "valid-minimal"


@dataclass
class RecordedRun:
    image: str
    command: Sequence[str]
    name: str
    mounts: Sequence[Mount]
    network: str | None
    timeout_seconds: int | None
    stdout_path: Path | None
    stderr_path: Path | None


class FakeDockerClient(DockerClient):
    """Test double for DockerClient that records run_container calls."""

    def __init__(
        self,
        *,
        exit_codes: Sequence[int] = (0,),
        timed_out: bool = False,
        score_text: str | None = None,
    ) -> None:
        super().__init__(binary="docker")
        self.runs: list[RecordedRun] = []
        self._exit_codes = list(exit_codes)
        self._timed_out = timed_out
        self._score_text = score_text
        self._call = 0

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
        del env, workdir, memory, cpus, pids_limit, detach, additional_networks, extra_hosts
        self.runs.append(
            RecordedRun(
                image=image,
                command=list(command),
                name=name,
                mounts=list(mounts),
                network=network,
                timeout_seconds=timeout_seconds,
                stdout_path=stdout_path,
                stderr_path=stderr_path,
            )
        )
        if stdout_path is not None:
            stdout_path.parent.mkdir(parents=True, exist_ok=True)
            stdout_path.write_bytes(b"stdout\n")
        if stderr_path is not None:
            stderr_path.parent.mkdir(parents=True, exist_ok=True)
            stderr_path.write_bytes(b"stderr\n")

        if self._score_text is not None:
            for mount in mounts:
                if mount.target == "/verifier-out":
                    score_path = mount.source / "score.txt"
                    score_path.write_text(self._score_text, encoding="utf-8")

        exit_code = self._exit_codes[min(self._call, len(self._exit_codes) - 1)]
        self._call += 1
        return DockerRunResult(
            exit_code=-1 if self._timed_out else exit_code,
            timed_out=self._timed_out,
            duration_seconds=0.1,
        )


def _task(tmp_path: Path, *, partial_credit: bool = False) -> Task:
    task = load_task(VALID)
    verifier_dir = tmp_path / "verifier"
    shutil.copytree(VALID / "verifier", verifier_dir)
    return Task(
        task_id=task.task_id,
        title=task.title,
        task_dir=tmp_path,
        repo=task.repo,
        prompt_file=task.prompt_file,
        environment=task.environment,
        verifier=VerifierSpec(
            entrypoint=verifier_dir / "verify.sh",
            timeout_seconds=30,
            partial_credit=partial_credit,
        ),
        limits=task.limits,
        context=task.context,
        tags=task.tags,
    )


def _workspace(tmp_path: Path, task: Task) -> Path:
    ws = tmp_path / "workspace"
    materialize_workspace(task, ws, tmp_path / "git-cache")
    return ws


def _workspace_digest(workspace: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(workspace.rglob("*")):
        if path.is_file():
            digest.update(str(path.relative_to(workspace)).encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


def test_pass_and_fail_verdicts(tmp_path: Path) -> None:
    task = _task(tmp_path)
    ws = _workspace(tmp_path, task)
    out_dir = tmp_path / "verifier-out"

    pass_result = run_verifier(
        task, ws, FakeDockerClient(exit_codes=[0]), "crunch-task:test", out_dir
    )
    assert pass_result == VerifierResult(passed=True, score=1.0, flaky=False, exit_code=0)
    assert (out_dir / "r1" / "result.json").is_file()

    fail_docker = FakeDockerClient(exit_codes=[1, 1])
    fail_result = run_verifier(task, ws, fail_docker, "crunch-task:test", tmp_path / "fail-out")
    assert fail_result == VerifierResult(passed=False, score=0.0, flaky=False, exit_code=1)
    assert len(fail_docker.runs) == 2


def test_partial_credit_score_read(tmp_path: Path) -> None:
    task = _task(tmp_path, partial_credit=True)
    ws = _workspace(tmp_path, task)
    out_dir = tmp_path / "verifier-out"

    result = run_verifier(
        task,
        ws,
        FakeDockerClient(exit_codes=[0], score_text="0.7"),
        "crunch-task:test",
        out_dir,
    )

    assert result.score == 0.7


def test_partial_credit_missing_score(tmp_path: Path) -> None:
    task = _task(tmp_path, partial_credit=True)
    ws = _workspace(tmp_path, task)

    with pytest.raises(VerifierError, match=r"score\.txt"):
        run_verifier(
            task,
            ws,
            FakeDockerClient(exit_codes=[0]),
            "crunch-task:test",
            tmp_path / "verifier-out",
        )


def test_exit_code_2_is_infra(tmp_path: Path) -> None:
    task = _task(tmp_path)
    ws = _workspace(tmp_path, task)

    with pytest.raises(VerifierError, match="exited with code 2"):
        run_verifier(
            task,
            ws,
            FakeDockerClient(exit_codes=[2]),
            "crunch-task:test",
            tmp_path / "verifier-out",
        )


def test_flake_detection(tmp_path: Path) -> None:
    task = _task(tmp_path)
    ws = _workspace(tmp_path, task)
    out_dir = tmp_path / "verifier-out"

    result = run_verifier(
        task,
        ws,
        FakeDockerClient(exit_codes=[1, 0]),
        "crunch-task:test",
        out_dir,
    )

    assert result == VerifierResult(passed=False, score=0.0, flaky=True, exit_code=1)
    assert (out_dir / "r2" / "result.json").is_file()


def test_workspace_not_mutated(tmp_path: Path) -> None:
    task = _task(tmp_path)
    ws = _workspace(tmp_path, task)
    before = _workspace_digest(ws)

    run_verifier(
        task,
        ws,
        FakeDockerClient(exit_codes=[0]),
        "crunch-task:test",
        tmp_path / "verifier-out",
    )

    assert _workspace_digest(ws) == before


def test_verifier_mount_readonly_and_no_network(tmp_path: Path) -> None:
    task = _task(tmp_path)
    ws = _workspace(tmp_path, task)
    fake = FakeDockerClient(exit_codes=[0])

    run_verifier(task, ws, fake, "crunch-task:img", tmp_path / "verifier-out")

    assert len(fake.runs) == 1
    recorded = fake.runs[0]
    assert recorded.image == "crunch-task:img"
    assert recorded.network is None
    assert recorded.command == ["bash", "/verifier/verify.sh"]

    mounts = {mount.target: mount for mount in recorded.mounts}
    assert mounts["/workspace"].read_only is False
    assert mounts["/workspace"].source != ws.resolve()
    assert mounts["/verifier"].read_only is True
    assert mounts["/verifier"].source == task.verifier.entrypoint.parent.resolve()
    assert mounts["/verifier-out"].read_only is False


@pytest.mark.docker
def test_real_docker_verifier(tmp_path: Path) -> None:
    task = _task(tmp_path)
    ws = _workspace(tmp_path, task)
    out_dir = tmp_path / "verifier-out"

    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text(
        "FROM alpine:3.20\nRUN apk add --no-cache bash\n",
        encoding="utf-8",
    )
    client = DockerClient()
    tag = "crunch-verifier-test:alpine"
    client.build_image(tmp_path, tag, dockerfile=dockerfile)

    result = run_verifier(task, ws, client, tag, out_dir, recheck_on_fail=False)

    assert result.passed is True
    assert result.score == 1.0
    assert (out_dir / "r1" / "stdout.log").exists()
    result_json = (out_dir / "r1" / "result.json").read_text(encoding="utf-8")
    assert json.loads(result_json)["passed"] is True
