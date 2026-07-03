"""Agent adapter registry."""

from __future__ import annotations

from crunch.agents.base import AgentAdapter, AgentConfig
from crunch.agents.claude_code import ClaudeCodeAdapter
from crunch.agents.codex_cli import CodexCliAdapter
from crunch.agents.echo import EchoAdapter
from crunch.agents.opencode import OpencodeAdapter
from crunch.errors import UnknownAgentKindError

ADAPTERS: dict[str, type[AgentAdapter]] = {
    EchoAdapter.kind: EchoAdapter,
    ClaudeCodeAdapter.kind: ClaudeCodeAdapter,
    CodexCliAdapter.kind: CodexCliAdapter,
    OpencodeAdapter.kind: OpencodeAdapter,
}


def get_adapter(config: AgentConfig) -> AgentAdapter:
    """Return a concrete adapter instance for the config's kind."""
    adapter_cls = ADAPTERS.get(config.kind)
    if adapter_cls is None:
        raise UnknownAgentKindError(f"unknown agent kind: {config.kind}")
    return adapter_cls(config)
