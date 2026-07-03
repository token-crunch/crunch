"""Tests for wave disclosure export."""

from __future__ import annotations

import csv
import json
import shutil
import uuid
from pathlib import Path

import pytest
from typer.testing import CliRunner

from crunch.cli import app
from crunch.config import HarnessConfig
from crunch.errors import SecretLeakError, WaveStateError
from crunch.export import export_wave
from crunch.models import ContextStrategy, RunRecord, RunStatus, WaveStatus
from crunch.store import ResultsStore
from crunch.wave import freeze_wave, verify_freeze

EXAMPLE_WAVE = Path(__file__).parent.parent / "examples" / "waves" / "wave-000-example"
PRICING = Path(__file__).parent.parent / "configs" / "pricing.yaml"
WAVE_ID = "wave-000-example"
CLI = CliRunner()


def _harness_config(tmp_path: Path) -> HarnessConfig:
    return HarnessConfig(
        waves_dir=tmp_path / "waves",
        runs_dir=tmp_path / "runs",
        db_path=tmp_path / "results.db",
        git_cache_dir=tmp_path / "git-cache",
        agents_dir=tmp_path / "agents",
        pricing_file=PRICING,
        docker_binary="docker",
        docker_memory="8g",
        docker_cpus=4.0,
        docker_pids_limit=4096,
        max_infra_retries=2,
        backoff_seconds=30,
        keep_workspace_tarball=True,
    )


def _open_store(db_path: Path) -> ResultsStore:
    store = ResultsStore(db_path)
    store.init_schema()
    return store


def _make_run(
    *,
    run_index: int,
    run_dir: str,
    started_at: str,
) -> RunRecord:
    return RunRecord(
        run_id=uuid.uuid4().hex,
        wave_id=WAVE_ID,
        task_id="echo-roundtrip",
        agent="echo",
        model="echo-1",
        context_strategy=ContextStrategy.NONE,
        run_index=run_index,
        attempt=1,
        harness_version="1.0.0",
        status=RunStatus.PASSED,
        failure_detail=None,
        score=1.0,
        input_tokens=10,
        output_tokens=5,
        cache_read_tokens=0,
        cache_write_tokens=0,
        cost_usd=0.0,
        cost_source="agent",
        wall_seconds=1.5,
        turns=1,
        run_dir=run_dir,
        started_at=started_at,
        finished_at="2026-07-01T12:00:01+00:00",
    )


def _seed_run_dir(
    cfg: HarnessConfig,
    *,
    run_index: int,
    log_text: str = "clean agent output\n",
) -> str:
    rel = f"{WAVE_ID}/echo-roundtrip/echo__echo-1__none/r{run_index}a1"
    run_dir = cfg.runs_dir / rel
    (run_dir / "raw").mkdir(parents=True)
    (run_dir / "meta.json").write_text("{}", encoding="utf-8")
    (run_dir / "raw" / "agent-stdout.log").write_text(log_text, encoding="utf-8")
    return rel


def _setup_retired_wave(tmp_path: Path) -> tuple[HarnessConfig, ResultsStore]:
    cfg = _harness_config(tmp_path)
    wave_dir = cfg.waves_dir / WAVE_ID
    shutil.copytree(EXAMPLE_WAVE, wave_dir)
    store = _open_store(cfg.db_path)
    store.insert_wave(WAVE_ID)
    freeze_wave(wave_dir, PRICING, store)
    store.set_wave_status(WAVE_ID, WaveStatus.RETIRED)

    rel0 = _seed_run_dir(cfg, run_index=0)
    rel1 = _seed_run_dir(cfg, run_index=1)
    store.insert_run(_make_run(run_index=0, run_dir=rel0, started_at="2026-07-01T12:00:00+00:00"))
    store.insert_run(_make_run(run_index=1, run_dir=rel1, started_at="2026-07-01T12:01:00+00:00"))
    return cfg, store


def test_export_layout_complete(tmp_path: Path) -> None:
    cfg, store = _setup_retired_wave(tmp_path)
    verifier_src = cfg.waves_dir / WAVE_ID / "tasks" / "echo-roundtrip" / "verifier" / "verify.sh"
    verifier_bytes = verifier_src.read_bytes()

    bundle_root = export_wave(WAVE_ID, cfg, store, tmp_path / "exports")

    assert bundle_root == tmp_path / "exports" / WAVE_ID
    assert (bundle_root / "wave.lock.json").is_file()
    assert (bundle_root / "pricing.snapshot.yaml").is_file()
    assert (bundle_root / "results.csv").is_file()
    assert (bundle_root / "EXPORT.json").is_file()
    assert (bundle_root / "tasks" / "echo-roundtrip" / "prompt.md").is_file()
    assert (bundle_root / "tasks" / "echo-roundtrip" / "verifier" / "verify.sh").is_file()
    assert (bundle_root / "tasks" / "echo-roundtrip" / "context" / "AGENTS.md").is_file()
    assert (bundle_root / "runs" / "echo-roundtrip" / "echo__echo-1__none" / "r0a1").is_dir()
    assert (bundle_root / "runs" / "echo-roundtrip" / "echo__echo-1__none" / "r1a1").is_dir()

    export_meta = json.loads((bundle_root / "EXPORT.json").read_text(encoding="utf-8"))
    assert export_meta["freeze_hash_verified"] is True
    assert export_meta["harness_version"]
    assert export_meta["exported_at"]

    verifier_out = bundle_root / "tasks" / "echo-roundtrip" / "verifier" / "verify.sh"
    assert verifier_out.read_bytes() == verifier_bytes
    store.close()


def test_results_csv_matches_store(tmp_path: Path) -> None:
    cfg, store = _setup_retired_wave(tmp_path)
    db_rows = store.query_runs(waves=[WAVE_ID])

    bundle_root = export_wave(WAVE_ID, cfg, store, tmp_path / "exports")
    with (bundle_root / "results.csv").open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))

    assert len(rows) == len(db_rows)
    assert rows[0].keys() == {
        "run_id",
        "wave_id",
        "task_id",
        "agent",
        "model",
        "context_strategy",
        "run_index",
        "attempt",
        "harness_version",
        "status",
        "failure_detail",
        "score",
        "input_tokens",
        "output_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
        "cost_usd",
        "cost_source",
        "wall_seconds",
        "turns",
        "run_dir",
        "started_at",
        "finished_at",
    }
    store.close()


def test_secret_aborts_and_cleans(tmp_path: Path) -> None:
    cfg, store = _setup_retired_wave(tmp_path)
    secret_key = "sk-ant-" + "a" * 24
    secret_log = f"token={secret_key}\n"
    _seed_run_dir(cfg, run_index=2, log_text=secret_log)
    store.insert_run(
        _make_run(
            run_index=2,
            run_dir=f"{WAVE_ID}/echo-roundtrip/echo__echo-1__none/r2a1",
            started_at="2026-07-01T12:02:00+00:00",
        )
    )

    out_dir = tmp_path / "exports"
    with pytest.raises(SecretLeakError):
        export_wave(WAVE_ID, cfg, store, out_dir)

    assert not (out_dir / WAVE_ID).exists()
    assert store.get_wave_status(WAVE_ID) == WaveStatus.RETIRED
    store.close()


def test_requires_retired_status(tmp_path: Path) -> None:
    cfg = _harness_config(tmp_path)
    wave_dir = cfg.waves_dir / WAVE_ID
    shutil.copytree(EXAMPLE_WAVE, wave_dir)
    store = _open_store(cfg.db_path)
    store.insert_wave(WAVE_ID)
    freeze_wave(wave_dir, PRICING, store)

    with pytest.raises(WaveStateError, match="must be retired or disclosed"):
        export_wave(WAVE_ID, cfg, store, tmp_path / "exports")

    config_path = tmp_path / "crunch.toml"
    config_path.write_text(
        "\n".join(
            [
                "schema_version = 1",
                "[paths]",
                f'waves_dir = "{cfg.waves_dir}"',
                f'runs_dir = "{cfg.runs_dir}"',
                f'db_path = "{cfg.db_path}"',
                f'git_cache_dir = "{cfg.git_cache_dir}"',
                f'pricing_file = "{PRICING}"',
            ]
        ),
        encoding="utf-8",
    )
    cli_exports = tmp_path / "cli-exports"
    result = CLI.invoke(
        app,
        [
            "--config",
            str(config_path),
            "wave",
            "export",
            WAVE_ID,
            "--out",
            str(cli_exports),
        ],
    )
    assert result.exit_code == 2
    store.close()


def test_tampered_wave_refused(tmp_path: Path) -> None:
    cfg, store = _setup_retired_wave(tmp_path)
    prompt = cfg.waves_dir / WAVE_ID / "tasks" / "echo-roundtrip" / "prompt.md"
    data = bytearray(prompt.read_bytes())
    data[0] ^= 0x01
    prompt.write_bytes(bytes(data))
    assert not verify_freeze(cfg.waves_dir / WAVE_ID)

    with pytest.raises(WaveStateError, match="freeze hash verification failed"):
        export_wave(WAVE_ID, cfg, store, tmp_path / "exports")

    store.close()


def test_marks_disclosed(tmp_path: Path) -> None:
    cfg, store = _setup_retired_wave(tmp_path)
    assert store.get_wave_status(WAVE_ID) == WaveStatus.RETIRED

    export_wave(WAVE_ID, cfg, store, tmp_path / "exports")

    assert store.get_wave_status(WAVE_ID) == WaveStatus.DISCLOSED
    store.close()
