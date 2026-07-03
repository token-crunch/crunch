"""Wave lifecycle: create, freeze, and verify-freeze."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path

from crunch.errors import ConfigError, TaskValidationError, WaveStateError
from crunch.models import WaveStatus
from crunch.store import ResultsStore
from crunch.taskspec import manifest_hash, validate_task_dir

_WAVE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
_LOCK_FILE = "wave.lock.json"


def _validate_wave_id(wave_id: str) -> None:
    if not _WAVE_ID_RE.match(wave_id):
        raise WaveStateError(f"invalid wave id: {wave_id}")


def create_wave(wave_id: str, waves_dir: Path, store: ResultsStore) -> Path:
    """Scaffold a draft wave directory and insert a database row."""
    _validate_wave_id(wave_id)
    wave_dir = waves_dir / wave_id
    if wave_dir.exists():
        raise WaveStateError(f"wave directory already exists: {wave_dir}")

    try:
        store.get_wave_status(wave_id)
    except WaveStateError as exc:
        if "unknown wave" not in str(exc):
            raise
    else:
        raise WaveStateError(f"wave already exists in database: {wave_id}")

    wave_dir.mkdir(parents=True)
    (wave_dir / "tasks").mkdir()
    (wave_dir / "wave.yaml").write_text(
        f"schema_version: 1\nwave_id: {wave_id}\n",
        encoding="utf-8",
    )
    store.insert_wave(wave_id)
    return wave_dir


def compute_content_manifest(wave_dir: Path) -> list[tuple[str, str, int]]:
    """Return sorted (posix_relpath, sha256_hex, size_bytes) for every file except the lock."""
    root = wave_dir.resolve()
    manifest: list[tuple[str, str, int]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if rel == _LOCK_FILE:
            continue
        data = path.read_bytes()
        manifest.append((rel, hashlib.sha256(data).hexdigest(), len(data)))
    return manifest


def _freeze_hash(manifest: list[tuple[str, str, int]]) -> str:
    payload = json.dumps(
        [list(entry) for entry in manifest],
        separators=(",", ":"),
        sort_keys=False,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def freeze_wave(wave_dir: Path, pricing_file: Path, store: ResultsStore) -> str:
    """Validate tasks, snapshot pricing, write wave.lock.json, and mark the wave frozen."""
    root = wave_dir.resolve()
    wave_id = root.name
    tasks_dir = root / "tasks"

    all_errors: list[str] = []
    task_dirs: list[Path] = []
    if tasks_dir.is_dir():
        for entry in sorted(tasks_dir.iterdir()):
            if not entry.is_dir():
                continue
            task_dirs.append(entry)
            for error in validate_task_dir(entry):
                all_errors.append(f"{entry.name}: {error}")

    if all_errors:
        raise TaskValidationError(all_errors)

    if not pricing_file.is_file():
        raise ConfigError(f"pricing file not found: {pricing_file}")

    shutil.copy2(pricing_file, root / "pricing.snapshot.yaml")
    manifest = compute_content_manifest(root)
    freeze_hash = _freeze_hash(manifest)
    frozen_at = datetime.now(UTC).isoformat()

    lock_path = root / _LOCK_FILE
    lock_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "freeze_hash": freeze_hash,
                "files": [list(entry) for entry in manifest],
                "frozen_at": frozen_at,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    for task_dir in task_dirs:
        store.upsert_task(wave_id, task_dir.name, manifest_hash(task_dir))

    store.set_wave_status(wave_id, WaveStatus.FROZEN, freeze_hash=freeze_hash)
    return freeze_hash


def verify_freeze(wave_dir: Path) -> bool:
    """Recompute the content manifest hash and compare it to wave.lock.json."""
    lock_path = wave_dir / _LOCK_FILE
    if not lock_path.is_file():
        return False

    lock_data = json.loads(lock_path.read_text(encoding="utf-8"))
    stored_hash = lock_data.get("freeze_hash")
    if not isinstance(stored_hash, str):
        return False

    return _freeze_hash(compute_content_manifest(wave_dir)) == stored_hash
