"""Tests for the Codex CLI agent adapter."""

from __future__ import annotations

from pathlib import Path

import pytest

from crunch.agents.base import load_agent_config
from crunch.agents.codex_cli import CodexCliAdapter
from crunch.agents.registry import get_adapter
from crunch.errors import AgentInvocationError, ConfigError
from crunch.models import ContextStrategy, EventKind, RunLimits

CODEX_CONFIG = Path("configs/agents/codex-cli.yaml")
FIXTURE = Path("tests/fixtures/transcripts/codex_exec.jsonl")


def _adapter() -> CodexCliAdapter:
    adapter = get_adapter(load_agent_config(CODEX_CONFIG))
    assert isinstance(adapter, CodexCliAdapter)
    return adapter


def test_parse_fixture_events_and_usage(tmp_path: Path) -> None:
    adapter = _adapter()
    transcript = tmp_path / "stdout.log"
    transcript.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")

    trajectory = adapter.parse_transcript(transcript)
    assert [event.kind for event in trajectory.events] == [
        EventKind.SYSTEM,
        EventKind.TOOL_CALL,
        EventKind.TOOL_RESULT,
        EventKind.ASSISTANT_MESSAGE,
        EventKind.RESULT,
    ]
    assert trajectory.events[1].tool_name == "command_execution"
    assert trajectory.turns == 1
    assert trajectory.reported_cost_usd is None
    assert trajectory.usage.input_tokens == 18240
    assert trajectory.usage.output_tokens == 186
    assert trajectory.usage.cache_read_tokens == 9216
    assert trajectory.usage.cache_write_tokens == 0
    assert trajectory.usage.complete is True


def test_build_command_flags(tmp_path: Path) -> None:
    adapter = _adapter()
    prompt = tmp_path / "prompt.md"
    prompt.write_text("secret prompt body\n", encoding="utf-8")
    limits = RunLimits(wall_clock_seconds=300, max_turns=5, budget_usd=1.0)

    command = adapter.build_command(str(prompt), "gpt-5.3-codex", limits)
    shell = command[2]

    assert command[:2] == ["bash", "-lc"]
    assert "codex exec" in shell
    assert "--model gpt-5.3-codex" in shell
    assert "--json" in shell
    assert "--skip-git-repo-check" in shell
    assert "--sandbox danger-full-access" in shell
    assert str(prompt) in shell
    assert "secret prompt body" not in shell


def test_mostly_garbage_stdout_raises(tmp_path: Path) -> None:
    adapter = _adapter()
    ok_line = FIXTURE.read_text(encoding="utf-8").splitlines()[0]
    garbage = "\n".join([ok_line, *["not-json"] * 8, ok_line])
    transcript = tmp_path / "stdout.log"
    transcript.write_text(garbage, encoding="utf-8")

    with pytest.raises(AgentInvocationError, match="unparseable"):
        adapter.parse_transcript(transcript)


@pytest.mark.parametrize(
    ("strategy", "expected"),
    [
        (ContextStrategy.NONE, ()),
        (ContextStrategy.AGENTS_MD, ("AGENTS.md",)),
        (ContextStrategy.SKILLS, (".agents/skills/",)),
        (ContextStrategy.OKF, ("okf/", "AGENTS.md")),
    ],
)
def test_context_targets_codex(
    strategy: ContextStrategy,
    expected: tuple[str, ...],
) -> None:
    adapter = _adapter()
    assert adapter.context_targets(strategy) == expected


def test_missing_cli_version_extra(tmp_path: Path) -> None:
    config_path = tmp_path / "agent.yaml"
    config_path.write_text(
        """\
schema_version: 1
name: codex-cli
kind: codex_cli
models:
  - gpt-5.3-codex
env_passthrough:
  - OPENAI_API_KEY
api_endpoints:
  - api.openai.com
extra: {}
"""
    )
    config = load_agent_config(config_path)
    with pytest.raises(ConfigError, match="cli_version"):
        CodexCliAdapter(config)


def test_load_agent_config_and_registry() -> None:
    config = load_agent_config(CODEX_CONFIG)
    adapter = get_adapter(config)
    assert isinstance(adapter, CodexCliAdapter)
    assert adapter.config.name == "codex-cli"
