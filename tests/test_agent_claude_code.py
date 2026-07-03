"""Tests for the Claude Code agent adapter."""

from __future__ import annotations

from pathlib import Path

import pytest

from crunch.agents.base import load_agent_config
from crunch.agents.claude_code import ClaudeCodeAdapter
from crunch.agents.registry import get_adapter
from crunch.errors import AgentInvocationError, ConfigError
from crunch.models import ContextStrategy, EventKind, RunLimits

CLAUDE_CONFIG = Path("configs/agents/claude-code.yaml")
FIXTURE = Path("tests/fixtures/transcripts/claude_code_stream.jsonl")


def _adapter() -> ClaudeCodeAdapter:
    adapter = get_adapter(load_agent_config(CLAUDE_CONFIG))
    assert isinstance(adapter, ClaudeCodeAdapter)
    return adapter


def test_parse_fixture_events_and_usage(tmp_path: Path) -> None:
    adapter = _adapter()
    transcript = tmp_path / "stdout.log"
    transcript.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")

    trajectory = adapter.parse_transcript(transcript)
    assert [event.kind for event in trajectory.events] == [
        EventKind.SYSTEM,
        EventKind.ASSISTANT_MESSAGE,
        EventKind.TOOL_CALL,
        EventKind.TOOL_RESULT,
        EventKind.ASSISTANT_MESSAGE,
        EventKind.RESULT,
    ]
    assert [event.seq for event in trajectory.events] == [1, 2, 3, 4, 5, 6]
    assert trajectory.events[2].tool_name == "Bash"
    assert trajectory.events[2].content == "ls -la"
    assert trajectory.turns == 2
    assert trajectory.reported_cost_usd == 0.0042
    assert trajectory.usage.input_tokens == 1200
    assert trajectory.usage.output_tokens == 350
    assert trajectory.usage.cache_read_tokens == 800
    assert trajectory.usage.cache_write_tokens == 100
    assert trajectory.usage.complete is True


def test_build_command_flags(tmp_path: Path) -> None:
    adapter = _adapter()
    prompt = tmp_path / "prompt.md"
    prompt.write_text("secret prompt body\n", encoding="utf-8")
    limits = RunLimits(wall_clock_seconds=300, max_turns=7, budget_usd=1.0)

    command = adapter.build_command(str(prompt), "claude-sonnet-4-6", limits)
    shell = command[2]

    assert command[:2] == ["bash", "-lc"]
    assert "--output-format stream-json" in shell
    assert "--verbose" in shell
    assert "--max-turns 7" in shell
    assert "--model claude-sonnet-4-6" in shell
    assert "--dangerously-skip-permissions" in shell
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


def test_one_bad_line_still_parses(tmp_path: Path) -> None:
    adapter = _adapter()
    lines = FIXTURE.read_text(encoding="utf-8").splitlines()
    lines.insert(2, "not-json")
    transcript = tmp_path / "stdout.log"
    transcript.write_text("\n".join(lines), encoding="utf-8")

    trajectory = adapter.parse_transcript(transcript)
    assert len(trajectory.events) == 6


@pytest.mark.parametrize(
    ("strategy", "expected"),
    [
        (ContextStrategy.NONE, ()),
        (ContextStrategy.AGENTS_MD, ("AGENTS.md", "CLAUDE.md")),
        (ContextStrategy.SKILLS, (".claude/skills/",)),
        (ContextStrategy.OKF, ("okf/", "AGENTS.md", "CLAUDE.md")),
    ],
)
def test_context_targets_claude(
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
name: claude-code
kind: claude_code
models:
  - claude-sonnet-4-6
env_passthrough:
  - ANTHROPIC_API_KEY
api_endpoints:
  - api.anthropic.com
extra:
  permission_flag: "--dangerously-skip-permissions"
"""
    )
    config = load_agent_config(config_path)
    with pytest.raises(ConfigError, match="cli_version"):
        ClaudeCodeAdapter(config)


def test_load_agent_config_and_registry() -> None:
    config = load_agent_config(CLAUDE_CONFIG)
    adapter = get_adapter(config)
    assert isinstance(adapter, ClaudeCodeAdapter)
    assert adapter.config.name == "claude-code"
