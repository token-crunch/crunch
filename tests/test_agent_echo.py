"""Tests for the echo agent adapter."""

from __future__ import annotations

import subprocess
from pathlib import Path

from crunch.agents.base import load_agent_config
from crunch.agents.registry import get_adapter
from crunch.models import RunLimits

ECHO_CONFIG = Path("configs/agents/echo.yaml")


def test_echo_end_to_end_local(tmp_path: Path) -> None:
    adapter = get_adapter(load_agent_config(ECHO_CONFIG))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    prompt = tmp_path / "prompt.md"
    prompt.write_text("ECHO-TASK-SENTINEL\n")

    limits = RunLimits(wall_clock_seconds=300, max_turns=5, budget_usd=0.10)
    command = adapter.build_command(str(prompt), "echo-1", limits)
    shell = command[2].replace("/workspace", str(workspace))

    result = subprocess.run(  # noqa: S603  # argv built from echo adapter under test
        ["/bin/bash", "-lc", shell],
        capture_output=True,
        text=True,
        check=True,
        cwd=tmp_path,
    )

    assert (workspace / "ECHO.txt").read_text() == "ECHO-TASK-SENTINEL\n"
    stdout_path = tmp_path / "stdout.log"
    stdout_path.write_text(result.stdout)
    trajectory = adapter.parse_transcript(stdout_path)
    assert trajectory.turns == 1
    assert trajectory.reported_cost_usd == 0.0
    assert trajectory.usage.input_tokens == 1
    assert trajectory.usage.output_tokens == 1
    assert trajectory.usage.complete is True
