"""Tests for the public example wave fixture."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

from crunch.taskspec import validate_task_dir

EXAMPLE_TASK = (
    Path(__file__).parent.parent
    / "examples"
    / "waves"
    / "wave-000-example"
    / "tasks"
    / "echo-roundtrip"
)
VERIFY_SH = EXAMPLE_TASK / "verifier" / "verify.sh"


def test_example_task_validates() -> None:
    assert validate_task_dir(EXAMPLE_TASK) == []


def test_tarball_hash_correct() -> None:
    tarball = EXAMPLE_TASK / "repo.tar.gz"
    expected = hashlib.sha256(tarball.read_bytes()).hexdigest()
    manifest = (EXAMPLE_TASK / "task.yaml").read_text(encoding="utf-8")
    assert expected in manifest


def test_verify_sh_pass_and_fail(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    env = {"WORKSPACE_DIR": str(workspace)}

    fail = subprocess.run(  # noqa: S603  # verify.sh is a repo fixture with fixed path
        [str(VERIFY_SH)],
        check=False,
        env=env,
        capture_output=True,
        text=True,
    )
    assert fail.returncode == 1

    (workspace / "ECHO.txt").write_text("ECHO-TASK-SENTINEL\nrest of prompt\n", encoding="utf-8")
    ok = subprocess.run(  # noqa: S603  # verify.sh is a repo fixture with fixed path
        [str(VERIFY_SH)],
        check=False,
        env=env,
        capture_output=True,
        text=True,
    )
    assert ok.returncode == 0
