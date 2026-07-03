"""Tests for pricing table loading and cost computation."""

from __future__ import annotations

from pathlib import Path

import pytest

from crunch.errors import ConfigError
from crunch.models import TokenUsage, Trajectory
from crunch.pricing import ModelPricing, compute_cost, load_pricing, resolve_cost

PRICING = Path(__file__).parent.parent / "configs" / "pricing.yaml"


def test_compute_cost_arithmetic() -> None:
    pricing = ModelPricing(
        input_per_mtok=2.0,
        output_per_mtok=3.0,
        cache_read_per_mtok=0.5,
        cache_write_per_mtok=1.0,
    )
    usage = TokenUsage(
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        cache_read_tokens=1_000_000,
        cache_write_tokens=1_000_000,
        complete=True,
    )
    assert compute_cost(usage, pricing) == 6.5


def test_resolve_prefers_agent_reported() -> None:
    trajectory = Trajectory(
        events=(),
        usage=TokenUsage(0, 0, 0, 0, complete=True),
        reported_cost_usd=1.23,
        turns=1,
    )
    cost, source = resolve_cost(trajectory, "echo-1", {})
    assert cost == 1.23
    assert source == "agent"


def test_resolve_falls_back_to_table() -> None:
    table = {
        "echo-1": ModelPricing(1.0, 2.0, 0.1, 0.2),
    }
    trajectory = Trajectory(
        events=(),
        usage=TokenUsage(1_000_000, 0, 0, 0, complete=True),
        reported_cost_usd=None,
        turns=1,
    )
    cost, source = resolve_cost(trajectory, "echo-1", table)
    assert cost == 1.0
    assert source == "pricing_table"


def test_unknown_model_raises() -> None:
    trajectory = Trajectory(
        events=(),
        usage=TokenUsage(0, 0, 0, 0, complete=False),
        reported_cost_usd=None,
        turns=0,
    )
    with pytest.raises(ConfigError, match="missing-model"):
        resolve_cost(trajectory, "missing-model", {})


def test_negative_price_rejected(tmp_path: Path) -> None:
    path = tmp_path / "pricing.yaml"
    path.write_text(
        "schema_version: 1\n"
        "models:\n"
        "  bad:\n"
        "    input_per_mtok: -1.0\n"
        "    output_per_mtok: 1.0\n"
        "    cache_read_per_mtok: 0.0\n"
        "    cache_write_per_mtok: 0.0\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="negative price"):
        load_pricing(path)


def test_load_example_pricing_file() -> None:
    table = load_pricing(PRICING)
    assert "echo-1" in table
    assert table["echo-1"].input_per_mtok == 0.0
