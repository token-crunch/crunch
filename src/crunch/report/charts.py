"""Matplotlib chart rendering for benchmark reports."""

from __future__ import annotations

# Matplotlib's type stubs are incomplete; confine loosened checking to this module.
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportPrivateImportUsage=false
import matplotlib

matplotlib.use("agg")

from collections.abc import Sequence
from pathlib import Path

import matplotlib.pyplot as plt
from matplotlib.figure import Figure

from crunch.report.tables import CellAggregate


def _cell_label(cell: CellAggregate) -> str:
    return f"{cell.agent}/{cell.model}/{cell.strategy.value}"


def _save_figure(fig: Figure, stem: str, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    png_path = out_dir / f"{stem}.png"
    svg_path = out_dir / f"{stem}.svg"
    fig.savefig(png_path, dpi=300, bbox_inches="tight")
    fig.savefig(svg_path, bbox_inches="tight")
    plt.close(fig)
    return [png_path, svg_path]


def render_pass_rate(aggregates: Sequence[CellAggregate], out_dir: Path) -> list[Path]:
    """Grouped bar chart of pass rates per agent/model/strategy cell."""
    if not aggregates:
        msg = "cannot render pass_rate chart from empty aggregates"
        raise ValueError(msg)

    labels = [_cell_label(cell) for cell in aggregates]
    rates = [cell.pass_rate for cell in aggregates]
    strategies = sorted({cell.strategy.value for cell in aggregates})
    strategy_index = {value: index for index, value in enumerate(strategies)}
    x = [float(index) for index in range(len(aggregates))]
    colors = [f"C{strategy_index[cell.strategy.value]}" for cell in aggregates]

    fig, ax = plt.subplots(figsize=(max(8.0, len(aggregates) * 0.8), 5.0))
    ax.bar(x, rates, color=colors)
    ax.set_xticks(x)
    ax.set_xticklabels(labels, rotation=45, ha="right")
    ax.set_ylim(0.0, 1.0)
    ax.set_ylabel("pass rate")
    ax.set_title("Pass rate by agent / model / strategy")
    fig.tight_layout()
    return _save_figure(fig, "pass_rate", out_dir)


def render_cost_per_resolved(aggregates: Sequence[CellAggregate], out_dir: Path) -> list[Path]:
    """Bar chart of cost per resolved run; zero-pass cells annotated with infinity."""
    if not aggregates:
        msg = "cannot render cost_per_resolved chart from empty aggregates"
        raise ValueError(msg)

    labels = [_cell_label(cell) for cell in aggregates]
    finite_values = [
        cell.cost_per_resolved_usd for cell in aggregates if cell.cost_per_resolved_usd is not None
    ]
    axis_max = max(finite_values) if finite_values else 1.0
    heights = [
        cell.cost_per_resolved_usd if cell.cost_per_resolved_usd is not None else axis_max
        for cell in aggregates
    ]
    x = [float(index) for index in range(len(aggregates))]

    fig, ax = plt.subplots(figsize=(max(8.0, len(aggregates) * 0.8), 5.0))
    ax.bar(x, heights, color="C0")
    ax.set_xticks(x)
    ax.set_xticklabels(labels, rotation=45, ha="right")
    ax.set_ylabel("cost per resolved (USD)")
    ax.set_title("Cost per resolved run")
    for bar_index, cell in enumerate(aggregates):
        if cell.cost_per_resolved_usd is None:
            ax.annotate(
                "∞",
                xy=(x[bar_index], heights[bar_index]),
                xytext=(0, 3),
                textcoords="offset points",
                ha="center",
                va="bottom",
                fontsize=12,
            )
        elif cell.cost_per_resolved_usd > 0:
            ax.annotate(
                f"{cell.cost_per_resolved_usd:.4g}",
                xy=(x[bar_index], heights[bar_index]),
                xytext=(0, 3),
                textcoords="offset points",
                ha="center",
                va="bottom",
                fontsize=8,
            )
    fig.tight_layout()
    return _save_figure(fig, "cost_per_resolved", out_dir)


def render_tokens(aggregates: Sequence[CellAggregate], out_dir: Path) -> list[Path]:
    """Stacked bar chart of mean input and output tokens per cell."""
    if not aggregates:
        msg = "cannot render tokens chart from empty aggregates"
        raise ValueError(msg)

    labels = [_cell_label(cell) for cell in aggregates]
    tokens_in = [cell.mean_tokens_in or 0.0 for cell in aggregates]
    tokens_out = [cell.mean_tokens_out or 0.0 for cell in aggregates]
    x = [float(index) for index in range(len(aggregates))]

    fig, ax = plt.subplots(figsize=(max(8.0, len(aggregates) * 0.8), 5.0))
    ax.bar(x, tokens_in, label="input", color="C0")
    ax.bar(x, tokens_out, bottom=tokens_in, label="output", color="C1")
    ax.set_xticks(x)
    ax.set_xticklabels(labels, rotation=45, ha="right")
    ax.set_ylabel("mean tokens")
    ax.set_title("Mean tokens per run (stacked in/out)")
    ax.legend()
    fig.tight_layout()
    return _save_figure(fig, "tokens", out_dir)


def render_variance(aggregates: Sequence[CellAggregate], out_dir: Path) -> list[Path]:
    """Pass rate with Wilson 95% confidence interval error bars."""
    if not aggregates:
        msg = "cannot render variance chart from empty aggregates"
        raise ValueError(msg)

    labels = [_cell_label(cell) for cell in aggregates]
    rates = [cell.pass_rate for cell in aggregates]
    lower = [cell.pass_rate - cell.pass_ci_low for cell in aggregates]
    upper = [cell.pass_ci_high - cell.pass_rate for cell in aggregates]
    x = [float(index) for index in range(len(aggregates))]

    fig, ax = plt.subplots(figsize=(max(8.0, len(aggregates) * 0.8), 5.0))
    ax.errorbar(
        x,
        rates,
        yerr=[lower, upper],
        fmt="o",
        capsize=4,
        color="C0",
    )
    ax.set_xticks(x)
    ax.set_xticklabels(labels, rotation=45, ha="right")
    ax.set_ylim(0.0, 1.0)
    ax.set_ylabel("pass rate")
    ax.set_title("Pass rate with Wilson 95% interval")
    fig.tight_layout()
    return _save_figure(fig, "variance", out_dir)


def render_all_charts(aggregates: Sequence[CellAggregate], out_dir: Path) -> list[Path]:
    """Render all report chart families as PNG and SVG files."""
    if not aggregates:
        msg = "cannot render charts from empty aggregates"
        raise ValueError(msg)

    paths: list[Path] = []
    paths.extend(render_pass_rate(aggregates, out_dir))
    paths.extend(render_cost_per_resolved(aggregates, out_dir))
    paths.extend(render_tokens(aggregates, out_dir))
    paths.extend(render_variance(aggregates, out_dir))
    return paths
