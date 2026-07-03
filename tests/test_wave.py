"""Tests for wave lifecycle."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from crunch.errors import TaskValidationError, WaveStateError
from crunch.models import WaveStatus
from crunch.store import ResultsStore
from crunch.wave import compute_content_manifest, create_wave, freeze_wave, verify_freeze

EXAMPLE_WAVE = Path(__file__).parent.parent / "examples" / "waves" / "wave-000-example"
PRICING = Path(__file__).parent.parent / "configs" / "pricing.yaml"
FIXTURES = Path(__file__).parent / "fixtures" / "tasks"


def _open_store(db_path: Path) -> ResultsStore:
    store = ResultsStore(db_path)
    store.init_schema()
    return store


def _copy_example_wave(dest: Path) -> Path:
    wave_dir = dest / "wave-000-example"
    shutil.copytree(EXAMPLE_WAVE, wave_dir)
    return wave_dir


def test_create_scaffold_and_db_row(tmp_path: Path) -> None:
    store = _open_store(tmp_path / "results.db")
    wave_dir = create_wave("wave-test", tmp_path / "waves", store)

    assert wave_dir.is_dir()
    assert (wave_dir / "wave.yaml").is_file()
    assert (wave_dir / "tasks").is_dir()
    assert store.get_wave_status("wave-test") == WaveStatus.DRAFT
    store.close()


def test_create_duplicate_rejected(tmp_path: Path) -> None:
    store = _open_store(tmp_path / "results.db")
    waves_dir = tmp_path / "waves"
    create_wave("wave-test", waves_dir, store)

    with pytest.raises(WaveStateError, match="already exists"):
        create_wave("wave-test", waves_dir, store)
    store.close()


def test_freeze_hash_deterministic(tmp_path: Path) -> None:
    wave_a = _copy_example_wave(tmp_path / "a")
    wave_b = tmp_path / "b" / "wave-000-example"
    shutil.copytree(wave_a, wave_b)

    manifest_a = compute_content_manifest(wave_a)
    manifest_b = compute_content_manifest(wave_b)
    assert manifest_a == manifest_b
    assert compute_content_manifest(wave_a) == manifest_a

    store_a = _open_store(tmp_path / "a.db")
    store_a.insert_wave("wave-000-example")
    first_hash = freeze_wave(wave_a, PRICING, store_a)
    assert verify_freeze(wave_a)

    store_b = _open_store(tmp_path / "b.db")
    store_b.insert_wave("wave-000-example")
    second_hash = freeze_wave(wave_b, PRICING, store_b)
    assert first_hash == second_hash
    store_a.close()
    store_b.close()


def test_freeze_detects_tamper(tmp_path: Path) -> None:
    store = _open_store(tmp_path / "results.db")
    wave_dir = _copy_example_wave(tmp_path)
    store.insert_wave(wave_dir.name)
    freeze_wave(wave_dir, PRICING, store)
    assert verify_freeze(wave_dir)

    verify_sh = wave_dir / "tasks" / "echo-roundtrip" / "verifier" / "verify.sh"
    data = bytearray(verify_sh.read_bytes())
    data[0] ^= 0x01
    verify_sh.write_bytes(bytes(data))

    assert verify_freeze(wave_dir) is False
    store.close()


def test_freeze_invalid_task_aborts(tmp_path: Path) -> None:
    store = _open_store(tmp_path / "results.db")
    wave_dir = create_wave("wave-broken", tmp_path / "waves", store)
    broken_task = wave_dir / "tasks" / "broken-task"
    shutil.copytree(FIXTURES / "task-id-mismatch", broken_task)

    with pytest.raises(TaskValidationError) as exc_info:
        freeze_wave(wave_dir, PRICING, store)

    assert exc_info.value.errors
    assert store.get_wave_status("wave-broken") == WaveStatus.DRAFT
    assert not (wave_dir / "wave.lock.json").exists()
    assert not (wave_dir / "pricing.snapshot.yaml").exists()
    store.close()


def test_retire_requires_frozen(tmp_path: Path) -> None:
    store = _open_store(tmp_path / "results.db")
    create_wave("wave-draft", tmp_path / "waves", store)

    with pytest.raises(WaveStateError, match="invalid wave status transition"):
        store.set_wave_status("wave-draft", WaveStatus.RETIRED)

    store.close()
