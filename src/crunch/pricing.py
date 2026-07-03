"""Model pricing table loading and cost computation."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import yaml

from crunch.errors import ConfigError
from crunch.models import TokenUsage, Trajectory


@dataclass(frozen=True, slots=True)
class ModelPricing:
    input_per_mtok: float
    output_per_mtok: float
    cache_read_per_mtok: float
    cache_write_per_mtok: float


def load_pricing(path: Path) -> Mapping[str, ModelPricing]:
    """Load the pricing table from YAML."""
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"pricing file not found: {path}") from exc

    try:
        raw = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"unparseable pricing file: {path}") from exc

    if not isinstance(raw, dict):
        raise ConfigError("pricing file must be a mapping")

    raw_dict = cast(dict[object, object], raw)
    if raw_dict.get("schema_version") != 1:
        raise ConfigError("pricing schema_version must be 1")

    models_raw = raw_dict.get("models")
    if not isinstance(models_raw, dict):
        raise ConfigError("pricing models must be a mapping")

    models_dict = cast(dict[object, object], models_raw)
    pricing: dict[str, ModelPricing] = {}
    for model_name_obj, entry_obj in models_dict.items():
        if not isinstance(model_name_obj, str):
            raise ConfigError("pricing model name must be a string")
        if not isinstance(entry_obj, dict):
            raise ConfigError(f"pricing entry for {model_name_obj!r} must be a mapping")
        entry = cast(dict[object, object], entry_obj)
        pricing[model_name_obj] = _parse_model_pricing(model_name_obj, entry)
    return pricing


def _parse_model_pricing(model: str, entry: Mapping[object, object]) -> ModelPricing:
    fields = (
        "input_per_mtok",
        "output_per_mtok",
        "cache_read_per_mtok",
        "cache_write_per_mtok",
    )
    values: dict[str, float] = {}
    for field in fields:
        raw_value = entry.get(field)
        if not isinstance(raw_value, (int, float)):
            raise ConfigError(f"pricing entry for {model!r} missing {field}")
        value = float(raw_value)
        if value < 0:
            raise ConfigError(f"negative price for {model!r}.{field}")
        values[field] = value
    return ModelPricing(
        input_per_mtok=values["input_per_mtok"],
        output_per_mtok=values["output_per_mtok"],
        cache_read_per_mtok=values["cache_read_per_mtok"],
        cache_write_per_mtok=values["cache_write_per_mtok"],
    )


def compute_cost(usage: TokenUsage, pricing: ModelPricing) -> float:
    """Compute USD cost from token usage and per-million rates."""
    total = (
        usage.input_tokens * pricing.input_per_mtok
        + usage.output_tokens * pricing.output_per_mtok
        + usage.cache_read_tokens * pricing.cache_read_per_mtok
        + usage.cache_write_tokens * pricing.cache_write_per_mtok
    ) / 1_000_000
    return round(total, 6)


def resolve_cost(
    trajectory: Trajectory,
    model: str,
    table: Mapping[str, ModelPricing],
) -> tuple[float, str]:
    """Resolve run cost from agent report or the pricing table."""
    if trajectory.reported_cost_usd is not None:
        return trajectory.reported_cost_usd, "agent"
    pricing = table.get(model)
    if pricing is None:
        raise ConfigError(f"model {model!r} missing from pricing table")
    return compute_cost(trajectory.usage, pricing), "pricing_table"
