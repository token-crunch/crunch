"""Typer CLI entry point for crunch."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Annotated

import typer

from crunch import __version__
from crunch.agents.base import AgentConfig, load_agent_config
from crunch.agents.registry import get_adapter
from crunch.config import HarnessConfig, load_config
from crunch.dockerio import DockerClient
from crunch.doctor import run_doctor
from crunch.errors import (
    ConfigError,
    CrunchError,
    SecretLeakError,
    TaskValidationError,
    UnknownAgentKindError,
    WaveStateError,
)
from crunch.export import export_wave
from crunch.matrix import (
    MatrixCell,
    MatrixSpec,
    MatrixSummary,
    expand_matrix,
    load_matrix,
    run_matrix,
)
from crunch.models import ContextStrategy, RunKey, RunRecord, RunStatus, WaveStatus
from crunch.pricing import load_pricing
from crunch.report.charts import render_all_charts
from crunch.report.tables import aggregate, per_task_rows, render_markdown
from crunch.runner import RunRequest, execute_run
from crunch.store import ResultsStore
from crunch.taskspec import load_task, validate_task_dir
from crunch.wave import create_wave, freeze_wave

app = typer.Typer(no_args_is_help=True)
db_app = typer.Typer(no_args_is_help=True)
task_app = typer.Typer(no_args_is_help=True)
wave_app = typer.Typer(no_args_is_help=True)
matrix_app = typer.Typer(no_args_is_help=True)
app.add_typer(db_app, name="db")
app.add_typer(task_app, name="task")
app.add_typer(wave_app, name="wave")
app.add_typer(matrix_app, name="matrix")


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


@task_app.command("flag")
def task_flag(
    wave_id: str,
    task_id: str,
    reason: Annotated[str, typer.Option("--reason", help="Reason the task is flagged.")],
    config: Annotated[
        Path | None,
        typer.Option("--config", help="Path to crunch.toml."),
    ] = None,
) -> None:
    """Manually flag a task so it is excluded from reports."""
    cfg = load_config(config or _default_config_path())
    with ResultsStore(cfg.db_path) as store:
        store.init_schema()
        if not store.task_exists(wave_id, task_id):
            typer.echo(f"unknown task: {wave_id}/{task_id}", err=True)
            raise typer.Exit(2)
        store.flag_task(wave_id, task_id, reason)


@app.command("doctor")
def doctor_command(
    config: Annotated[
        Path | None,
        typer.Option("--config", help="Path to crunch.toml."),
    ] = None,
) -> None:
    """Run preflight diagnostics for docker, paths, DB, env vars, and pricing."""
    cfg = load_config(config or _default_config_path())
    checks = run_doctor(cfg, DockerClient(cfg.docker_binary))
    failed = False
    for check in checks:
        status = "ok" if check.ok else "FAIL"
        typer.echo(f"{status} {check.name} {check.detail}")
        if not check.ok:
            failed = True
    if failed:
        raise typer.Exit(5)


@wave_app.command("create")
def wave_create(
    wave_id: str,
    config: Annotated[
        Path | None,
        typer.Option("--config", help="Path to crunch.toml."),
    ] = None,
) -> None:
    """Scaffold a draft wave directory and insert a database row."""
    cfg = load_config(config or _default_config_path())
    try:
        with ResultsStore(cfg.db_path) as store:
            store.init_schema()
            wave_dir = create_wave(wave_id, cfg.waves_dir, store)
    except WaveStateError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    typer.echo(str(wave_dir))


@wave_app.command("freeze")
def wave_freeze(
    wave_id: str,
    config: Annotated[
        Path | None,
        typer.Option("--config", help="Path to crunch.toml."),
    ] = None,
) -> None:
    """Validate tasks, snapshot pricing, and freeze a wave."""
    cfg = load_config(config or _default_config_path())
    wave_dir = cfg.waves_dir / wave_id
    try:
        with ResultsStore(cfg.db_path) as store:
            store.init_schema()
            freeze_hash = freeze_wave(wave_dir, cfg.pricing_file, store)
    except TaskValidationError as exc:
        for error in exc.errors:
            typer.echo(error)
        raise typer.Exit(3) from exc
    typer.echo(freeze_hash)


def _matrix_agent_configs(
    agents_dir: Path, spec_agents: tuple[tuple[str, str], ...]
) -> dict[str, AgentConfig]:
    configs: dict[str, AgentConfig] = {}
    for agent_name, _model in spec_agents:
        if agent_name in configs:
            continue
        configs[agent_name] = load_agent_config(agents_dir / f"{agent_name}.yaml")
    return configs


def _echo_matrix_plan(cells: list[MatrixCell]) -> None:
    for cell in cells:
        typer.echo(
            f"{cell.task_id} {cell.agent} {cell.model} {cell.strategy.value} {cell.run_index}"
        )


def _execute_matrix_cli(
    spec: MatrixSpec,
    cfg: HarnessConfig,
    *,
    resume: bool,
) -> MatrixSummary:
    try:
        with ResultsStore(cfg.db_path) as store:
            store.init_schema()
            return run_matrix(
                spec,
                cfg,
                store,
                DockerClient(cfg.docker_binary),
                resume=resume,
                dry_run=False,
                sleep=time.sleep,
            )
    except ConfigError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    except TaskValidationError as exc:
        for error in exc.errors:
            typer.echo(error)
        raise typer.Exit(3) from exc
    except CrunchError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc


@matrix_app.command("run")
def matrix_run(
    matrix_yaml: Path,
    resume: Annotated[
        bool,
        typer.Option("--resume", help="Skip cells with a valid stored run."),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Expand and validate only; print the cell plan."),
    ] = False,
    config: Annotated[
        Path | None,
        typer.Option("--config", help="Path to crunch.toml."),
    ] = None,
) -> None:
    """Expand, validate, and execute a run matrix sequentially."""
    cfg = load_config(config or _default_config_path())
    try:
        spec = load_matrix(matrix_yaml)
        wave_dir = cfg.waves_dir / spec.wave
        agent_configs = _matrix_agent_configs(cfg.agents_dir, spec.agents)
        pricing = load_pricing(cfg.pricing_file)
        cells = expand_matrix(spec, wave_dir, agent_configs, pricing)
    except ConfigError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    except TaskValidationError as exc:
        for error in exc.errors:
            typer.echo(error)
        raise typer.Exit(3) from exc

    if dry_run:
        _echo_matrix_plan(cells)
        return

    summary = _execute_matrix_cli(spec, cfg, resume=resume)

    typer.echo(
        f"matrix complete: total={summary.total} executed={summary.executed} "
        f"skipped={summary.skipped} passed={summary.passed} failed={summary.failed} "
        f"infra_error={summary.infra_error}"
    )


@app.command("run")
def run_command(
    wave: Annotated[str, typer.Option("--wave", help="Wave id to run against.")],
    task: Annotated[str, typer.Option("--task", help="Task id within the wave.")],
    agent: Annotated[str, typer.Option("--agent", help="Agent config name.")],
    model: Annotated[str, typer.Option("--model", help="Model id for the agent.")],
    strategy: Annotated[
        ContextStrategy,
        typer.Option("--strategy", help="Context injection strategy."),
    ],
    run_index: Annotated[
        int,
        typer.Option("--run-index", help="Repeat index within the matrix cell."),
    ] = 0,
    config: Annotated[
        Path | None,
        typer.Option("--config", help="Path to crunch.toml."),
    ] = None,
) -> None:
    """Execute one run end-to-end against a frozen wave."""
    cfg = load_config(config or _default_config_path())
    agent_config_path = cfg.agents_dir / f"{agent}.yaml"
    try:
        agent_config = load_agent_config(agent_config_path)
        get_adapter(agent_config)
        task_obj = load_task(cfg.waves_dir / wave / "tasks" / task)
        request = RunRequest(
            task=task_obj,
            agent_config=agent_config,
            model=model,
            strategy=strategy,
            run_index=run_index,
            limits=task_obj.limits,
        )
        with ResultsStore(cfg.db_path) as store:
            store.init_schema()
            record = execute_run(
                request,
                wave,
                cfg,
                store,
                DockerClient(cfg.docker_binary),
                sleep=time.sleep,
            )
    except UnknownAgentKindError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    except WaveStateError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(3) from exc
    except CrunchError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    if record.status == RunStatus.INFRA_ERROR:
        typer.echo(f"{record.status.value} {record.run_dir}", err=True)
        raise typer.Exit(4)
    typer.echo(f"{record.status.value} {record.run_dir}")


def _run_key(record: RunRecord) -> RunKey:
    return RunKey(
        wave_id=record.wave_id,
        task_id=record.task_id,
        agent=record.agent,
        model=record.model,
        context_strategy=record.context_strategy,
        run_index=record.run_index,
        harness_version=record.harness_version,
    )


def _latest_runs(records: list[RunRecord]) -> list[RunRecord]:
    by_key: dict[RunKey, RunRecord] = {}
    for record in records:
        key = _run_key(record)
        current = by_key.get(key)
        if current is None or record.attempt > current.attempt:
            by_key[key] = record
    return list(by_key.values())


def _hygiene_counts(
    store: ResultsStore,
    *,
    waves: tuple[str, ...],
    agents: tuple[str, ...],
    models: tuple[str, ...],
    strategies: tuple[ContextStrategy, ...],
) -> dict[str, int]:
    all_runs = store.query_runs(
        waves=waves,
        agents=agents,
        models=models,
        strategies=strategies,
    )
    latest = _latest_runs(all_runs)
    flagged_pairs = {
        (wave_id, task_id)
        for wave_id in {record.wave_id for record in latest} | set(waves)
        for task_id, _reason in store.flagged_tasks(wave_id)
    }
    excluded = [
        record for record in latest if (record.wave_id, record.task_id) not in flagged_pairs
    ]
    infra_error_runs = sum(1 for record in excluded if record.status == RunStatus.INFRA_ERROR)
    needs_review_runs = sum(1 for record in excluded if record.status == RunStatus.NEEDS_REVIEW)
    wave_ids = waves or tuple({record.wave_id for record in all_runs})
    flagged_tasks = sum(len(store.flagged_tasks(wave_id)) for wave_id in wave_ids)
    return {
        "infra_error_runs": infra_error_runs,
        "needs_review_runs": needs_review_runs,
        "flagged_tasks": flagged_tasks,
    }


@app.command("report")
def report_command(
    out: Annotated[Path, typer.Option("--out", help="Output directory for report artifacts.")],
    waves: Annotated[
        list[str] | None,
        typer.Option("--wave", help="Filter to wave id (repeatable)."),
    ] = None,
    agents: Annotated[
        list[str] | None,
        typer.Option("--agent", help="Filter to agent (repeatable)."),
    ] = None,
    models: Annotated[
        list[str] | None,
        typer.Option("--model", help="Filter to model (repeatable)."),
    ] = None,
    strategies: Annotated[
        list[ContextStrategy] | None,
        typer.Option("--strategy", help="Filter to context strategy (repeatable)."),
    ] = None,
    config: Annotated[
        Path | None,
        typer.Option("--config", help="Path to crunch.toml."),
    ] = None,
) -> None:
    """Generate a Markdown report from stored run results."""
    cfg = load_config(config or _default_config_path())
    wave_filter = tuple(waves or ())
    agent_filter = tuple(agents or ())
    model_filter = tuple(models or ())
    strategy_filter = tuple(strategies or ())
    with ResultsStore(cfg.db_path) as store:
        store.init_schema()
        matching = store.query_runs(
            waves=wave_filter,
            agents=agent_filter,
            models=model_filter,
            strategies=strategy_filter,
        )
        if not matching:
            typer.echo("no runs match filters", err=True)
            raise typer.Exit(2)
        records = store.counted_runs(
            waves=wave_filter,
            agents=agent_filter,
            models=model_filter,
            strategies=strategy_filter,
        )
        hygiene = _hygiene_counts(
            store,
            waves=wave_filter,
            agents=agent_filter,
            models=model_filter,
            strategies=strategy_filter,
        )
    out.mkdir(parents=True, exist_ok=True)
    cell_aggregates = aggregate(records)
    markdown = render_markdown(cell_aggregates, per_task_rows(records), hygiene)
    (out / "report.md").write_text(markdown, encoding="utf-8")
    render_all_charts(cell_aggregates, out)


@wave_app.command("export")
def wave_export(
    wave_id: str,
    out: Annotated[
        Path,
        typer.Option("--out", help="Output directory for the disclosure bundle."),
    ],
    config: Annotated[
        Path | None,
        typer.Option("--config", help="Path to crunch.toml."),
    ] = None,
) -> None:
    """Build a disclosure bundle for a retired wave."""
    cfg = load_config(config or _default_config_path())
    try:
        with ResultsStore(cfg.db_path) as store:
            store.init_schema()
            bundle_root = export_wave(wave_id, cfg, store, out)
    except SecretLeakError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    except WaveStateError as exc:
        typer.echo(str(exc), err=True)
        if "freeze hash verification failed" in str(exc):
            raise typer.Exit(3) from exc
        raise typer.Exit(2) from exc
    typer.echo(str(bundle_root))


@wave_app.command("retire")
def wave_retire(
    wave_id: str,
    config: Annotated[
        Path | None,
        typer.Option("--config", help="Path to crunch.toml."),
    ] = None,
) -> None:
    """Transition a frozen wave to retired."""
    cfg = load_config(config or _default_config_path())
    try:
        with ResultsStore(cfg.db_path) as store:
            store.init_schema()
            store.set_wave_status(wave_id, WaveStatus.RETIRED)
    except WaveStateError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc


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
