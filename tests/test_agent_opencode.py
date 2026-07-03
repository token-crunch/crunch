"""Tests for the opencode agent adapter."""

from __future__ import annotations

from pathlib import Path

import pytest

from crunch.agents.base import load_agent_config
from crunch.agents.opencode import OpencodeAdapter
from crunch.agents.registry import get_adapter
from crunch.errors import AgentInvocationError, ConfigError
from crunch.models import EventKind, RunLimits

OPENCODE_CONFIG = Path("configs/agents/opencode.yaml")
FIXTURE = Path("tests/fixtures/transcripts/opencode_run.log")
NO_TOKENS_FIXTURE = Path("tests/fixtures/transcripts/opencode_run_no_tokens.log")


def _adapter() -> OpencodeAdapter:
    adapter = get_adapter(load_agent_config(OPENCODE_CONFIG))
    assert isinstance(adapter, OpencodeAdapter)
    return adapter


def test_parse_fixture_events_and_usage(tmp_path: Path) -> None:
    adapter = _adapter()
    transcript = tmp_path / "stdout.log"
    transcript.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")

    trajectory = adapter.parse_transcript(transcript)
    assert [event.kind for event in trajectory.events] == [
        EventKind.SYSTEM,
        EventKind.TOOL_CALL,
        EventKind.ASSISTANT_MESSAGE,
        EventKind.RESULT,
    ]
    assert trajectory.events[1].tool_name == "bash"
    assert trajectory.turns == 1
    assert trajectory.reported_cost_usd is None
    assert trajectory.usage.input_tokens == 450
    assert trajectory.usage.output_tokens == 22
    assert trajectory.usage.cache_read_tokens == 1200
    assert trajectory.usage.cache_write_tokens == 50
    assert trajectory.usage.complete is True


def test_usage_incomplete_marked(tmp_path: Path) -> None:
    adapter = _adapter()
    transcript = tmp_path / "stdout.log"
    transcript.write_text(NO_TOKENS_FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")

    trajectory = adapter.parse_transcript(transcript)
    assert trajectory.usage.input_tokens == 0
    assert trajectory.usage.output_tokens == 0
    assert trajectory.usage.cache_read_tokens == 0
    assert trajectory.usage.cache_write_tokens == 0
    assert trajectory.usage.complete is False


def test_build_command_flags(tmp_path: Path) -> None:
    adapter = _adapter()
    prompt = tmp_path / "prompt.md"
    prompt.write_text("secret prompt body\n", encoding="utf-8")
    limits = RunLimits(wall_clock_seconds=300, max_turns=5, budget_usd=1.0)

    command = adapter.build_command(str(prompt), "deepseek/deepseek-v3.2", limits)
    shell = command[2]

    assert command[:2] == ["bash", "-lc"]
    assert "opencode run" in shell
    assert "--model openrouter/deepseek/deepseek-v3.2" in shell
    assert "--print-logs" in shell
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


def test_missing_provider_extra(tmp_path: Path) -> None:
    config_path = tmp_path / "agent.yaml"
    config_path.write_text(
        """\
schema_version: 1
name: opencode
kind: opencode
models:
  - deepseek/deepseek-v3.2
env_passthrough:
  - OPENROUTER_API_KEY
api_endpoints:
  - openrouter.ai
extra:
  cli_version: "1.0.223"
"""
    )
    config = load_agent_config(config_path)
    with pytest.raises(ConfigError, match="provider"):
        OpencodeAdapter(config)


def test_missing_cli_version_extra(tmp_path: Path) -> None:
    config_path = tmp_path / "agent.yaml"
    config_path.write_text(
        """\
schema_version: 1
name: opencode
kind: opencode
models:
  - deepseek/deepseek-v3.2
env_passthrough:
  - OPENROUTER_API_KEY
api_endpoints:
  - openrouter.ai
extra:
  provider: openrouter
"""
    )
    config = load_agent_config(config_path)
    with pytest.raises(ConfigError, match="cli_version"):
        OpencodeAdapter(config)


def test_load_agent_config_and_registry() -> None:
    config = load_agent_config(OPENCODE_CONFIG)
    adapter = get_adapter(config)
    assert isinstance(adapter, OpencodeAdapter)
    assert adapter.config.name == "opencode"
