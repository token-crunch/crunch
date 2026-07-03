"""Tests for agent config loading and adapter registry."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from crunch.agents.base import AgentConfig, load_agent_config
from crunch.agents.echo import EchoAdapter
from crunch.agents.registry import get_adapter
from crunch.errors import ConfigError, UnknownAgentKindError
from crunch.models import ContextStrategy

ECHO_CONFIG = Path("configs/agents/echo.yaml")


def test_load_agent_config_and_registry() -> None:
    config = load_agent_config(ECHO_CONFIG)
    assert config.name == "echo"
    assert config.kind == "echo"
    assert config.models == ("echo-1",)

    adapter = get_adapter(config)
    assert isinstance(adapter, EchoAdapter)
    assert adapter.config is config


def test_unknown_kind_raises(tmp_path: Path) -> None:
    config_path = tmp_path / "agent.yaml"
    config_path.write_text(
        """\
schema_version: 1
name: broken
kind: nope
models:
  - echo-1
env_passthrough: []
api_endpoints: []
extra: {}
"""
    )
    config = load_agent_config(config_path)
    with pytest.raises(UnknownAgentKindError, match="nope"):
        get_adapter(config)


def test_env_missing_passthrough_raises(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_path = tmp_path / "agent.yaml"
    config_path.write_text(
        """\
schema_version: 1
name: test-agent
kind: echo
models:
  - echo-1
env_passthrough:
  - CRUNCH_TEST_MISSING_ENV
api_endpoints: []
extra: {}
"""
    )
    monkeypatch.delenv("CRUNCH_TEST_MISSING_ENV", raising=False)
    adapter = get_adapter(load_agent_config(config_path))
    with pytest.raises(ConfigError, match="CRUNCH_TEST_MISSING_ENV") as exc_info:
        adapter.env("echo-1")
    assert "super-secret-value" not in str(exc_info.value)


@pytest.mark.parametrize(
    ("strategy", "expected"),
    [
        (ContextStrategy.NONE, ()),
        (ContextStrategy.AGENTS_MD, ("AGENTS.md",)),
        (ContextStrategy.SKILLS, (".agents/skills/",)),
        (ContextStrategy.OKF, ("okf/", "AGENTS.md")),
    ],
)
def test_default_context_targets(
    strategy: ContextStrategy,
    expected: tuple[str, ...],
) -> None:
    adapter = get_adapter(load_agent_config(ECHO_CONFIG))
    assert adapter.context_targets(strategy) == expected


def test_agent_config_is_frozen() -> None:
    config = load_agent_config(ECHO_CONFIG)
    assert isinstance(config, AgentConfig)
    with pytest.raises(dataclasses.FrozenInstanceError):
        config.name = "other"  # pyright: ignore[reportAttributeAccessIssue]  # test immutability
