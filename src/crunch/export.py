"""Retired-wave disclosure export."""

from __future__ import annotations

import csv
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

from crunch import __version__
from crunch.config import HarnessConfig
from crunch.errors import SecretLeakError, WaveStateError
from crunch.models import RunRecord, WaveStatus
from crunch.redact import Redactor
from crunch.store import ResultsStore
from crunch.wave import verify_freeze

_MAX_SWEEP_BYTES = 10 * 1024 * 1024

_RUNS_COLUMNS = (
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
)


def _copy_wave_content(wave_dir: Path, bundle_root: Path) -> None:
    shutil.copytree(wave_dir / "tasks", bundle_root / "tasks")
    shutil.copy2(wave_dir / "wave.lock.json", bundle_root / "wave.lock.json")
    shutil.copy2(wave_dir / "pricing.snapshot.yaml", bundle_root / "pricing.snapshot.yaml")


def _copy_runs(wave_id: str, runs_dir: Path, bundle_root: Path) -> None:
    source = runs_dir / wave_id
    if not source.is_dir():
        return
    shutil.copytree(source, bundle_root / "runs")


def _run_record_row(record: RunRecord) -> list[object]:
    return [
        record.run_id,
        record.wave_id,
        record.task_id,
        record.agent,
        record.model,
        record.context_strategy.value,
        record.run_index,
        record.attempt,
        record.harness_version,
        record.status.value,
        record.failure_detail.value if record.failure_detail is not None else None,
        record.score,
        record.input_tokens,
        record.output_tokens,
        record.cache_read_tokens,
        record.cache_write_tokens,
        record.cost_usd,
        record.cost_source,
        record.wall_seconds,
        record.turns,
        record.run_dir,
        record.started_at,
        record.finished_at,
    ]


def _write_results_csv(store: ResultsStore, wave_id: str, bundle_root: Path) -> None:
    records = store.query_runs(waves=[wave_id])
    csv_path = bundle_root / "results.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(_RUNS_COLUMNS)
        for record in records:
            writer.writerow(_run_record_row(record))


def _sweep_for_secrets(bundle_root: Path) -> None:
    redactor = Redactor()
    for path in bundle_root.rglob("*"):
        if not path.is_file():
            continue
        if path.stat().st_size > _MAX_SWEEP_BYTES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if redactor.has_secrets(text):
            raise SecretLeakError(
                f"residual secret found in export bundle: {path.relative_to(bundle_root)}"
            )


def export_wave(
    wave_id: str,
    cfg: HarnessConfig,
    store: ResultsStore,
    out_dir: Path,
) -> Path:
    """Build a disclosure bundle for a retired wave and mark it disclosed."""
    status = store.get_wave_status(wave_id)
    if status not in (WaveStatus.RETIRED, WaveStatus.DISCLOSED):
        raise WaveStateError(f"wave must be retired or disclosed: {wave_id} is {status.value}")

    wave_dir = cfg.waves_dir / wave_id
    if not verify_freeze(wave_dir):
        raise WaveStateError(f"freeze hash verification failed for wave: {wave_id}")

    bundle_root = out_dir / wave_id
    if bundle_root.exists():
        shutil.rmtree(bundle_root)
    bundle_root.mkdir(parents=True)

    try:
        _copy_wave_content(wave_dir, bundle_root)
        _copy_runs(wave_id, cfg.runs_dir, bundle_root)
        _write_results_csv(store, wave_id, bundle_root)
        _sweep_for_secrets(bundle_root)
        export_meta = {
            "harness_version": __version__,
            "exported_at": datetime.now(UTC).isoformat(),
            "freeze_hash_verified": True,
        }
        (bundle_root / "EXPORT.json").write_text(
            json.dumps(export_meta, indent=2) + "\n",
            encoding="utf-8",
        )
    except Exception:
        if bundle_root.exists():
            shutil.rmtree(bundle_root)
        raise

    if status == WaveStatus.RETIRED:
        store.set_wave_status(wave_id, WaveStatus.DISCLOSED)

    return bundle_root
