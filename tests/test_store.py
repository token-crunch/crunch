"""Tests for crunch.store."""

from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path

import pytest

from crunch.errors import DuplicateRunError, WaveStateError
from crunch.models import ContextStrategy, FailureDetail, RunKey, RunRecord, RunStatus, WaveStatus
from crunch.store import ResultsStore


def _open_store(db_path: Path) -> ResultsStore:
    store = ResultsStore(db_path)
    store.init_schema()
    return store


def _seed_wave_task(store: ResultsStore, wave_id: str = "wave-001", task_id: str = "echo") -> None:
    store.insert_wave(wave_id)
    store.upsert_task(wave_id, task_id, "abc123")


def _make_run(
    *,
    wave_id: str = "wave-001",
    task_id: str = "echo",
    attempt: int = 1,
    status: RunStatus = RunStatus.PASSED,
    failure_detail: FailureDetail | None = None,
    run_index: int = 0,
) -> RunRecord:
    return RunRecord(
        run_id=uuid.uuid4().hex,
        wave_id=wave_id,
        task_id=task_id,
        agent="echo",
        model="echo-1",
        context_strategy=ContextStrategy.NONE,
        run_index=run_index,
        attempt=attempt,
        harness_version="1.0.0",
        status=status,
        failure_detail=failure_detail,
        score=1.0 if status == RunStatus.PASSED else 0.0,
        input_tokens=10,
        output_tokens=5,
        cache_read_tokens=0,
        cache_write_tokens=0,
        cost_usd=0.0,
        cost_source="agent",
        wall_seconds=1.5,
        turns=1,
        run_dir=f"{wave_id}/{task_id}/echo__echo-1__none/r{run_index}a{attempt}",
        started_at="2026-07-01T12:00:00+00:00",
        finished_at="2026-07-01T12:00:01+00:00",
    )


def test_init_schema_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "results.db"
    store = ResultsStore(db_path)
    store.init_schema()
    store.init_schema()

    conn = sqlite3.connect(db_path)
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    tables = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }
    conn.close()
    store.close()

    assert version == 1
    assert tables == {"waves", "tasks", "runs"}


def test_insert_and_query_run(tmp_path: Path) -> None:
    db_path = tmp_path / "results.db"
    store = _open_store(db_path)
    _seed_wave_task(store)

    record = _make_run()
    store.insert_run(record)

    rows = store.query_runs(waves=["wave-001"])
    store.close()

    assert len(rows) == 1
    assert rows[0] == record


def test_duplicate_run_rejected(tmp_path: Path) -> None:
    db_path = tmp_path / "results.db"
    store = _open_store(db_path)
    _seed_wave_task(store)

    record = _make_run()
    store.insert_run(record)

    with pytest.raises(DuplicateRunError):
        store.insert_run(record)

    store.close()


def test_wave_status_transition_enforced(tmp_path: Path) -> None:
    db_path = tmp_path / "results.db"
    store = _open_store(db_path)
    store.insert_wave("wave-001")
    store.upsert_task("wave-001", "echo", "abc123")
    store.set_wave_status("wave-001", WaveStatus.FROZEN, freeze_hash="deadbeef")
    store.set_wave_status("wave-001", WaveStatus.RETIRED)

    with pytest.raises(WaveStateError):
        store.set_wave_status("wave-001", WaveStatus.FROZEN)

    store.close()


def test_counted_runs_excludes_infra_and_flagged(tmp_path: Path) -> None:
    db_path = tmp_path / "results.db"
    store = _open_store(db_path)
    _seed_wave_task(store)
    store.upsert_task("wave-001", "flagged-task", "def456")

    infra = _make_run(
        attempt=1, status=RunStatus.INFRA_ERROR, failure_detail=FailureDetail.API_ERROR
    )
    passed = _make_run(attempt=2, status=RunStatus.PASSED)
    store.insert_run(infra)
    store.insert_run(passed)

    review = _make_run(
        attempt=1,
        status=RunStatus.NEEDS_REVIEW,
        failure_detail=FailureDetail.VERIFIER_FLAKE,
        run_index=1,
    )
    store.insert_run(review)

    flagged_run = _make_run(task_id="flagged-task", attempt=1, run_index=2)
    store.insert_run(flagged_run)
    store.flag_task("wave-001", "flagged-task", "verifier flake")

    counted = store.counted_runs(waves=["wave-001"])
    store.close()

    assert len(counted) == 1
    assert counted[0].attempt == 2
    assert counted[0].status == RunStatus.PASSED


def test_next_attempt(tmp_path: Path) -> None:
    db_path = tmp_path / "results.db"
    store = _open_store(db_path)
    _seed_wave_task(store)

    key = RunKey(
        wave_id="wave-001",
        task_id="echo",
        agent="echo",
        model="echo-1",
        context_strategy=ContextStrategy.NONE,
        run_index=0,
        harness_version="1.0.0",
    )

    assert store.next_attempt(key) == 1

    store.insert_run(_make_run(attempt=1))
    store.insert_run(_make_run(attempt=2))

    assert store.next_attempt(key) == 3
    store.close()
