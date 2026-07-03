"""Agent adapter base types and config loading."""

from __future__ import annotations

import abc
import os
import shlex
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, cast

import yaml

from crunch.errors import ConfigError
from crunch.models import ContextStrategy, RunLimits, Trajectory

_ALLOWED_AGENT_CONFIG_KEYS = frozenset(
    {
        "schema_version",
        "name",
        "kind",
        "models",
        "env_passthrough",
        "api_endpoints",
        "extra",
    }
)


@dataclass(frozen=True, slots=True)
class AgentConfig:
    name: str
    kind: str
    models: tuple[str, ...]
    env_passthrough: tuple[str, ...]
    api_endpoints: tuple[str, ...]
    extra: Mapping[str, str]


def _require_str(data: Mapping[str, object], key: str, path: Path) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise ConfigError(f"agent config {path}: {key} must be a non-empty string")
    return value


def _require_str_list(data: Mapping[str, object], key: str, path: Path) -> tuple[str, ...]:
    raw_value: object = data.get(key, [])
    if raw_value is None:
        raw_value = []
    if not isinstance(raw_value, list):
        raise ConfigError(f"agent config {path}: {key} must be a list")
    value_list = cast(list[object], raw_value)
    items: list[str] = []
    for index, item in enumerate(value_list):
        if not isinstance(item, str):
            raise ConfigError(f"agent config {path}: {key}[{index}] must be a string")
        items.append(item)
    return tuple(items)


def _require_extra(data: Mapping[str, object], path: Path) -> Mapping[str, str]:
    raw_value: object = data.get("extra", {})
    if raw_value is None:
        raw_value = {}
    if not isinstance(raw_value, dict):
        raise ConfigError(f"agent config {path}: extra must be a mapping")
    value_dict = cast(dict[object, object], raw_value)
    extra: dict[str, str] = {}
    for key_obj, item in value_dict.items():
        if not isinstance(key_obj, str):
            raise ConfigError(f"agent config {path}: extra keys must be strings")
        if not isinstance(item, str):
            raise ConfigError(f"agent config {path}: extra[{key_obj!r}] must be a string")
        extra[key_obj] = item
    return extra


def _object_dict(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    value_dict = cast(dict[object, object], value)
    normalized: dict[str, object] = {}
    for key_obj, item in value_dict.items():
        if not isinstance(key_obj, str):
            return None
        normalized[key_obj] = item
    return normalized


def load_agent_config(path: Path) -> AgentConfig:
    """Load and validate an agent YAML config file."""
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"agent config not found: {path}") from exc

    try:
        loaded_obj: object = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in agent config {path}: {exc}") from exc

    loaded = _object_dict(loaded_obj)
    if loaded is None:
        raise ConfigError(f"agent config must be a mapping: {path}")

    unknown = set(loaded) - _ALLOWED_AGENT_CONFIG_KEYS
    if unknown:
        unknown_key = sorted(unknown)[0]
        raise ConfigError(f"unknown key in agent config: {unknown_key}")

    if loaded.get("schema_version") != 1:
        raise ConfigError("schema_version must be 1")

    return AgentConfig(
        name=_require_str(loaded, "name", path),
        kind=_require_str(loaded, "kind", path),
        models=_require_str_list(loaded, "models", path),
        env_passthrough=_require_str_list(loaded, "env_passthrough", path),
        api_endpoints=_require_str_list(loaded, "api_endpoints", path),
        extra=_require_extra(loaded, path),
    )


class AgentAdapter(abc.ABC):
    kind: ClassVar[str]

    def __init__(self, config: AgentConfig) -> None:
        self.config = config

    @abc.abstractmethod
    def install_script(self) -> str:
        """Bash script that installs the agent CLI inside the task image."""

    @abc.abstractmethod
    def build_command(self, prompt_path: str, model: str, limits: RunLimits) -> list[str]:
        """Full argv to run the agent non-interactively against /workspace."""

    @abc.abstractmethod
    def parse_transcript(self, stdout_path: Path) -> Trajectory:
        """Parse the agent's raw output into a normalized Trajectory."""

    def context_targets(self, strategy: ContextStrategy) -> tuple[str, ...]:
        """Workspace-relative destination paths for a context artifact."""
        match strategy:
            case ContextStrategy.NONE:
                return ()
            case ContextStrategy.AGENTS_MD:
                return ("AGENTS.md",)
            case ContextStrategy.SKILLS:
                return (".agents/skills/",)
            case ContextStrategy.OKF:
                return ("okf/", "AGENTS.md")

    def env(self, model: str) -> dict[str, str]:
        """Resolved env for the agent container from passthrough host vars."""
        del model
        resolved: dict[str, str] = {}
        for name in self.config.env_passthrough:
            if name not in os.environ:
                raise ConfigError(f"missing required environment variable: {name}")
            resolved[name] = os.environ[name]
        return resolved


def quote_shell(value: str) -> str:
    """Return a shell-safe quoted string."""
    return shlex.quote(value)
