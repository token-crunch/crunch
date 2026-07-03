"""Typer CLI entry point for crunch."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated

import typer

from crunch import __version__
from crunch.config import load_config
from crunch.store import ResultsStore
from crunch.taskspec import validate_task_dir

app = typer.Typer(no_args_is_help=True)
db_app = typer.Typer(no_args_is_help=True)
task_app = typer.Typer(no_args_is_help=True)
app.add_typer(db_app, name="db")
app.add_typer(task_app, name="task")


def _default_config_path() -> Path:
    env = os.environ.get("CRUNCH_CONFIG")
    return Path(env) if env else Path("crunch.toml")


@db_app.command("init")
def db_init(
    config: Annotated[
        Path | None,
        typer.Option("--config", help="Path to crunch.toml."),
    ] = None,
) -> None:
    """Create or upgrade the results database schema."""
    cfg = load_config(config or _default_config_path())
    with ResultsStore(cfg.db_path) as store:
        store.init_schema()


@task_app.command("validate")
def task_validate(task_dir: Path) -> None:
    """Validate a task directory manifest and layout."""
    errors = validate_task_dir(task_dir)
    if errors:
        for error in errors:
            typer.echo(error)
        raise typer.Exit(3)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"crunch {__version__}")
        raise typer.Exit(0)


@app.callback()
def main(
    version: bool = typer.Option(
        False,
        "--version",
        help="Show version and exit.",
        callback=_version_callback,
        is_eager=True,
    ),
) -> None:
    """Agentic-coding benchmark harness."""
