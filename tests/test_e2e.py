"""End-to-end integration tests (require Docker)."""

from __future__ import annotations

import csv
import json
import re
import shutil
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from crunch.cli import app
from crunch.models import RunStatus
from crunch.store import ResultsStore
from crunch.wave import freeze_wave, verify_freeze

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_WAVE = REPO_ROOT / "examples" / "waves" / "wave-000-example"
PRICING = REPO_ROOT / "configs" / "pricing.yaml"
WAVE_ID = "wave-000-example"
CLI = CliRunner()
CHART_STEMS = ("pass_rate", "cost_per_resolved", "tokens", "variance")
MATRIX_SUMMARY_RE = re.compile(
    r"matrix complete: total=(?P<total>\d+) executed=(?P<executed>\d+) "
    r"skipped=(?P<skipped>\d+) passed=(?P<passed>\d+) failed=(?P<failed>\d+) "
    r"infra_error=(?P<infra_error>\d+)"
)
README_CRUNCH_RE = re.compile(r"`(crunch [^`]+)`")


def _write_crunch_toml(root: Path) -> Path:
    data = root / "data"
    waves = data / "waves"
    runs = data / "runs"
    db = data / "results.db"
    cache = data / "git-cache"
    agents = REPO_ROOT / "configs" / "agents"
    pricing = REPO_ROOT / "configs" / "pricing.yaml"
    path = root / "crunch.toml"
    path.write_text(
        "\n".join(
            [
                "schema_version = 1",
                "",
                "[paths]",
                f'waves_dir = "{waves}"',
                f'runs_dir = "{runs}"',
                f'db_path = "{db}"',
                f'git_cache_dir = "{cache}"',
                f'agents_dir = "{agents}"',
                f'pricing_file = "{pricing}"',
                "",
                "[docker]",
                'binary = "docker"',
                'memory = "8g"',
                "cpus = 4.0",
                "pids_limit = 4096",
                "",
                "[retry]",
                "max_infra_retries = 2",
                "backoff_seconds = 30",
                "",
                "[artifacts]",
                "keep_workspace_tarball = true",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return path


def _write_e2e_matrix(path: Path) -> None:
    path.write_text(
        "\n".join(
            [
                "schema_version: 1",
                f"wave: {WAVE_ID}",
                "tasks: all",
                "agents:",
                "  - agent: echo",
                "    model: echo-1",
                "strategies: [none, agents_md]",
                "runs_per_cell: 2",
                "",
            ]
        ),
        encoding="utf-8",
    )


def _freeze_example_wave(cfg_path: Path) -> None:
    from crunch.config import load_config

    cfg = load_config(cfg_path)
    wave_dir = cfg.waves_dir / WAVE_ID
    shutil.copytree(EXAMPLE_WAVE, wave_dir)
    store = ResultsStore(cfg.db_path)
    store.init_schema()
    store.insert_wave(WAVE_ID)
    freeze_wave(wave_dir, cfg.pricing_file, store)
    store.close()
    assert verify_freeze(wave_dir)


def _parse_matrix_summary(output: str) -> dict[str, int]:
    for line in output.splitlines():
        match = MATRIX_SUMMARY_RE.search(line)
        if match:
            return {key: int(value) for key, value in match.groupdict().items()}
    msg = f"matrix summary line not found in output:\n{output}"
    raise AssertionError(msg)


def _passed_rows(db_path: Path) -> list[tuple[str, str]]:
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT status, task_id FROM runs WHERE wave_id = ? ORDER BY task_id, run_index",
            (WAVE_ID,),
        ).fetchall()
    finally:
        conn.close()
    return [(str(status), str(task_id)) for status, task_id in rows]


@pytest.fixture
def e2e_home(tmp_path: Path) -> Path:
    root = tmp_path / "home"
    root.mkdir()
    cfg_path = _write_crunch_toml(root)
    _write_e2e_matrix(root / "matrix.yaml")
    _freeze_example_wave(cfg_path)
    return root


def _run_matrix(cfg_path: Path, matrix_yaml: Path, *, resume: bool = False) -> dict[str, int]:
    argv = ["matrix", "run", str(matrix_yaml), "--config", str(cfg_path)]
    if resume:
        argv.append("--resume")
    result = CLI.invoke(app, argv)
    assert result.exit_code == 0, result.output
    return _parse_matrix_summary(result.output)


def _assert_report_artifacts(report_dir: Path) -> None:
    report_md = report_dir / "report.md"
    assert report_md.is_file()
    body = report_md.read_text(encoding="utf-8")
    assert "| Agent |" in body or "| agent |" in body.lower()
    assert "pass" in body.lower()
    for stem in CHART_STEMS:
        png = report_dir / f"{stem}.png"
        svg = report_dir / f"{stem}.svg"
        assert png.is_file() and svg.is_file()
        assert png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
        assert "<svg" in svg.read_text(encoding="utf-8")


def _assert_export_bundle(export_dir: Path) -> None:
    bundle = export_dir / WAVE_ID
    assert (bundle / "EXPORT.json").is_file()
    assert (bundle / "results.csv").is_file()
    assert (bundle / "wave.lock.json").is_file()
    meta = json.loads((bundle / "EXPORT.json").read_text(encoding="utf-8"))
    assert meta["freeze_hash_verified"] is True
    with (bundle / "results.csv").open(encoding="utf-8", newline="") as handle:
        csv_rows = list(csv.DictReader(handle))
    assert len(csv_rows) == 4
    assert all(row["status"] == RunStatus.PASSED.value for row in csv_rows)


@pytest.mark.docker
def test_e2e_matrix_report_export(e2e_home: Path) -> None:
    cfg_path = e2e_home / "crunch.toml"
    matrix_yaml = e2e_home / "matrix.yaml"
    report_dir = e2e_home / "reports"
    export_dir = e2e_home / "exports"
    db_path = e2e_home / "data" / "results.db"

    init = CLI.invoke(app, ["db", "init", "--config", str(cfg_path)])
    assert init.exit_code == 0

    summary = _run_matrix(cfg_path, matrix_yaml)
    assert summary == {
        "total": 4,
        "executed": 4,
        "skipped": 0,
        "passed": 4,
        "failed": 0,
        "infra_error": 0,
    }

    rows = _passed_rows(db_path)
    assert len(rows) == 4
    assert all(status == RunStatus.PASSED.value for status, _ in rows)

    report = CLI.invoke(
        app,
        ["report", "--out", str(report_dir), "--wave", WAVE_ID, "--config", str(cfg_path)],
    )
    assert report.exit_code == 0, report.output
    _assert_report_artifacts(report_dir)

    retire = CLI.invoke(app, ["wave", "retire", WAVE_ID, "--config", str(cfg_path)])
    assert retire.exit_code == 0, retire.output

    export = CLI.invoke(
        app,
        ["wave", "export", WAVE_ID, "--out", str(export_dir), "--config", str(cfg_path)],
    )
    assert export.exit_code == 0, export.output
    _assert_export_bundle(export_dir)


@pytest.mark.docker
def test_e2e_resume_after_interrupt(e2e_home: Path) -> None:
    cfg_path = e2e_home / "crunch.toml"
    matrix_yaml = e2e_home / "matrix.yaml"

    first_summary = _run_matrix(cfg_path, matrix_yaml)
    assert first_summary["executed"] == 4

    second_summary = _run_matrix(cfg_path, matrix_yaml, resume=True)
    assert second_summary["total"] == first_summary["total"]
    assert second_summary["skipped"] == second_summary["total"]
    assert second_summary["executed"] == 0


def test_readme_commands_exist() -> None:
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    commands = README_CRUNCH_RE.findall(readme)
    assert commands, "README must document crunch commands in backticks"
    seen: set[str] = set()
    for command in commands:
        if command in seen:
            continue
        seen.add(command)
        parts = command.split()
        assert parts[0] == "crunch"
        help_argv = [*parts[1:], "--help"] if len(parts) > 1 else ["--help"]
        result = CLI.invoke(app, help_argv)
        assert result.exit_code == 0, f"{command} --help failed: {result.output}"
