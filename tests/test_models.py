"""Tests for crunch.models."""

from __future__ import annotations

import dataclasses

import pytest

from crunch.models import (
    ContextStrategy,
    EventKind,
    FailureDetail,
    RunKey,
    RunStatus,
    WaveStatus,
    model_slug,
)


def test_model_slug() -> None:
    assert model_slug("deepseek/deepseek-v3.2") == "deepseek-deepseek-v3.2"
    assert model_slug("a:b/c") == "a-b-c"
    assert model_slug("plain-name") == "plain-name"


def test_enums_match_db_values() -> None:
    assert ContextStrategy.NONE == "none"
    assert ContextStrategy.AGENTS_MD == "agents_md"
    assert ContextStrategy.SKILLS == "skills"
    assert ContextStrategy.OKF == "okf"

    assert RunStatus.PASSED == "passed"
    assert RunStatus.FAILED == "failed"
    assert RunStatus.INFRA_ERROR == "infra_error"
    assert RunStatus.NEEDS_REVIEW == "needs_review"

    assert FailureDetail.VERIFIER_FAILED == "verifier_failed"
    assert FailureDetail.TIMEOUT == "timeout"
    assert FailureDetail.TURN_LIMIT == "turn_limit"
    assert FailureDetail.BUDGET_EXCEEDED == "budget_exceeded"
    assert FailureDetail.AGENT_CRASH == "agent_crash"
    assert FailureDetail.CONTAINER_ERROR == "container_error"
    assert FailureDetail.API_ERROR == "api_error"
    assert FailureDetail.VERIFIER_ERROR == "verifier_error"
    assert FailureDetail.VERIFIER_FLAKE == "verifier_flake"

    assert WaveStatus.DRAFT == "draft"
    assert WaveStatus.FROZEN == "frozen"
    assert WaveStatus.RETIRED == "retired"
    assert WaveStatus.DISCLOSED == "disclosed"

    assert EventKind.SYSTEM == "system"
    assert EventKind.USER_MESSAGE == "user_message"
    assert EventKind.ASSISTANT_MESSAGE == "assistant_message"
    assert EventKind.TOOL_CALL == "tool_call"
    assert EventKind.TOOL_RESULT == "tool_result"
    assert EventKind.RESULT == "result"


def test_frozen() -> None:
    key = RunKey(
        wave_id="w1",
        task_id="t1",
        agent="echo",
        model="echo-1",
        context_strategy=ContextStrategy.NONE,
        run_index=0,
        harness_version="1.0.0",
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        key.wave_id = "w2"  # pyright: ignore[reportAttributeAccessIssue]  # test immutability
