"""Shared run-orchestrator dataclasses."""

from __future__ import annotations

from dataclasses import dataclass

from crunch.agents.base import AgentConfig
from crunch.dockerio import DockerRunResult
from crunch.models import ContextStrategy, FailureDetail, RunLimits
from crunch.taskspec import Task


@dataclass(frozen=True, slots=True)
class RunRequest:
    task: Task
    agent_config: AgentConfig
    model: str
    strategy: ContextStrategy
    run_index: int
    limits: RunLimits


@dataclass(frozen=True, slots=True)
class AgentPhase:
    task_image: str
    combined_image: str
    run_result: DockerRunResult
    limit_breach: FailureDetail | None
    trajectory_parseable: bool
