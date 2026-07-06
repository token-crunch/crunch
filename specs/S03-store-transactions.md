# S03 — Explicit transactions on `ResultsStore`

**Source:** IMPROVEMENTS.md #3. **Size:** M.
**Merge order:** within the `store.py` group, after S02 and S04 (S02 → S04 → S03 →
S05). No development-time dependencies.

## Context (current behavior)

Every mutating method on `ResultsStore` (`src/crunch/store.py`) issues its statement(s)
and immediately calls `self._conn.commit()`:

- `insert_wave` (`store.py:171-176`)
- `set_wave_status` (`store.py:178-210`)
- `upsert_task` (`store.py:221-230`)
- `flag_task` (`store.py:232-237`)
- `insert_run` (`store.py:253-297`)

Multi-step logical operations therefore commit piecemeal. The worst case is
`freeze_wave` in `src/crunch/wave.py:75-121`: it loops
`store.upsert_task(wave_id, task_dir.name, manifest_hash(task_dir))` over every task
(`wave.py:117-118`) and then calls
`store.set_wave_status(wave_id, WaveStatus.FROZEN, freeze_hash=...)` (`wave.py:120`).
A crash mid-loop (e.g. an unreadable task file inside `manifest_hash`) leaves some
tasks upserted, others not, and the wave still `draft` — a partially frozen wave with
no rollback.

`create_wave` (`wave.py:26-48`) has a milder variant: directory scaffolding plus one
`insert_wave`, single statement, no change needed.

## Goal

Give the store an explicit transaction context manager; make each logical operation
commit exactly once; wrap the freeze DB writes so they are atomic.

## Binding interface

In `src/crunch/store.py`:

```python
from collections.abc import Iterator
from contextlib import contextmanager

class ResultsStore:
    @contextmanager
    def transaction(self) -> Iterator[None]:
        """All writes inside the block commit together or roll back together."""
```

Semantics:

- Entering executes `BEGIN IMMEDIATE` (take the write lock up front so the block can't
  fail halfway due to lock upgrades). Normal exit commits; any exception rolls back and
  re-raises.
- Nesting `transaction()` raises `WaveStateError("transaction already in progress")` —
  no savepoint support; keep it simple and explicit.
- While a transaction is open, mutator methods (`insert_wave`, `set_wave_status`,
  `upsert_task`, `flag_task`, `insert_run`) **defer** their commit to the context
  manager. Outside a transaction they auto-commit exactly as today.

Implementation shape: an internal `self._in_transaction: bool` flag plus a private
`_commit_if_autonomous()` helper that every mutator calls in place of the current
`self._conn.commit()`; `transaction()` flips the flag in a `try/finally`.

## Tasks

1. Add the `_in_transaction` flag (initialized `False` in `__init__`), the
   `_commit_if_autonomous()` helper, and the `transaction()` context manager per the
   binding interface.
2. Replace every `self._conn.commit()` in the five mutators with
   `self._commit_if_autonomous()`. Note `insert_run` catches `sqlite3.IntegrityError`
   and re-raises `DuplicateRunError` (`store.py:292-297`); inside a transaction the
   rollback in `transaction()` handles cleanup — make sure the `IntegrityError` →
   `DuplicateRunError` translation still happens before the rollback (it does
   naturally: the except clause runs first, the CM's rollback runs as the exception
   propagates).
3. In `src/crunch/wave.py` `freeze_wave`, wrap the DB writes atomically:

   ```python
   with store.transaction():
       for task_dir in task_dirs:
           store.upsert_task(wave_id, task_dir.name, manifest_hash(task_dir))
       store.set_wave_status(wave_id, WaveStatus.FROZEN, freeze_hash=freeze_hash)
   ```

   Move this block **before** writing `wave.lock.json` or keep the current order?
   Keep the current file-then-DB order (lock file written first, `wave.py:102-115`):
   if the DB transaction then fails, the wave is still `draft` in the DB, which is the
   source of truth for `set_wave_status`; a stale lock file is overwritten by the next
   successful freeze. Document this ordering decision in a short comment.
4. Update SPEC §12 (`SPEC.md:598`) and §14 (wave lifecycle, `SPEC.md:688`) with one
   sentence each: store exposes `transaction()`; freeze's task upserts + status flip
   are atomic.

## Tests

`tests/test_store.py`:

1. `test_transaction_commits_on_success` — inside `transaction()`, `insert_wave` +
   `upsert_task`; after the block, reopen a **second** store on the same path and
   assert both rows visible.
2. `test_transaction_rolls_back_on_error` — inside `transaction()`, `insert_wave`
   then raise `RuntimeError`; assert the exception propagates and, via a second store,
   that no wave row exists.
3. `test_transaction_nesting_rejected` — nested `with store.transaction():` raises
   `WaveStateError`.
4. `test_mutators_autocommit_outside_transaction` — plain `insert_wave` (no
   transaction) is durable when read through a second store instance (guards against
   accidentally deferring all commits).
5. `test_duplicate_run_inside_transaction` — in a transaction, `insert_run` twice with
   the same key: `DuplicateRunError` raised, transaction rolled back, neither row
   persisted.

`tests/test_wave.py`:

6. `test_freeze_wave_atomic_on_midloop_failure` — build a wave dir with two valid
   tasks (reuse the existing wave/task fixture helpers in `tests/test_wave.py` /
   `tests/conftest.py`); monkeypatch `crunch.wave.manifest_hash` to succeed for the
   first task and raise `OSError` for the second. Assert: exception propagates, the
   wave's DB status is still `draft`, and **zero** task rows exist for the wave.

## Acceptance

```
uv run pre-commit run --all-files --hook-stage pre-commit
uv run basedpyright
uv run pytest -m "not docker" -q --cov=src/crunch --cov-fail-under=80
```

All pre-existing tests pass unmodified.

## Out of scope

- busy_timeout / connection settings (S02); schema versioning (S04).
- Savepoints/nested transactions; retrofitting `transaction()` into `export.py` or the
  runner (their writes are single-statement today).
