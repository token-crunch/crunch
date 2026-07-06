# S02 — Make `ResultsStore` safe for concurrent writers

**Source:** IMPROVEMENTS.md #2. **Size:** S.
**Merge order:** first among the `store.py` specs (S02 → S04 → S03 → S05). No
dependencies.

## Context (current behavior)

`ResultsStore.__init__` (`src/crunch/store.py:141-146`):

```python
def __init__(self, db_path: Path) -> None:
    self._db_path = db_path
    self._conn = sqlite3.connect(db_path)
    self._conn.row_factory = sqlite3.Row
    self._conn.execute("PRAGMA journal_mode=WAL")
    self._conn.execute("PRAGMA foreign_keys=ON")
```

Problems:

- No `PRAGMA busy_timeout`. With WAL, readers don't block, but two **writers** (a
  concurrent matrix sweep — see spec S01 — or two `crunch` processes sharing
  `results.db`) collide: the second writer gets `sqlite3.OperationalError: database is
  locked` immediately instead of waiting for the first to commit.
- The concurrency model is undocumented. `sqlite3.connect` defaults to
  `check_same_thread=True`, so a store instance is bound to its creating thread, but
  nothing states this or tests it.

## Goal

One connection per thread stays the model (S01 opens a store per worker). This spec
makes multiple simultaneous connections to the same DB file well-behaved: writers wait
up to a configurable timeout instead of failing instantly.

## Binding interface

```python
_DEFAULT_BUSY_TIMEOUT_MS = 30_000

class ResultsStore:
    def __init__(self, db_path: Path, *, busy_timeout_ms: int = _DEFAULT_BUSY_TIMEOUT_MS) -> None: ...
```

- `busy_timeout_ms` must be ≥ 0; raise `ValueError` otherwise (this is a programming
  error, not a config error — no config key is added).
- `__init__` executes, in order: `PRAGMA journal_mode=WAL`,
  `PRAGMA busy_timeout=<busy_timeout_ms>`, `PRAGMA foreign_keys=ON`.
- `check_same_thread` stays at its default (`True`). Document the threading contract in
  the class docstring: *one `ResultsStore` per thread; concurrent access to the same
  database file is safe across store instances (WAL + busy_timeout).*

## Tasks

1. Add the `busy_timeout_ms` keyword-only parameter and the `PRAGMA busy_timeout`
   statement to `__init__` per the binding interface, plus the `ValueError` guard.
2. Extend the `ResultsStore` class docstring (`store.py:139`) with the threading and
   multi-process contract stated above.
3. Update SPEC §12 ("Results Store (SQLite)", `SPEC.md:598`) with one sentence
   documenting WAL + busy_timeout and the store-per-thread rule.

## Tests (`tests/test_store.py`)

Follow the existing style in `tests/test_store.py` (stores opened on `tmp_path`
databases). Add:

1. `test_busy_timeout_pragma_applied` — open a store with `busy_timeout_ms=1234`;
   `store._conn.execute("PRAGMA busy_timeout").fetchone()[0] == 1234`. (Accessing the
   private `_conn` in tests is acceptable and already done implicitly via store
   methods; if `basedpyright` complains about private access, add a narrowly scoped,
   justified suppression per GUARDRAILS suppression policy.)
2. `test_busy_timeout_negative_rejected` — `busy_timeout_ms=-1` raises `ValueError`.
3. `test_concurrent_writer_waits_for_lock` — the behavioral core:
   - Store A on `tmp_path / "db.sqlite"`, `init_schema()`, then start an explicit
     write transaction holding the lock: `store_a._conn.execute("BEGIN IMMEDIATE")`
     followed by an `INSERT` into `waves`.
   - In a `threading.Thread`, open store B on the same path with
     `busy_timeout_ms=5000` and call `store_b.insert_wave("w2")`, recording success or
     exception.
   - Main thread sleeps ~0.2 s via `time.sleep` is **forbidden** by the
     forbidden-patterns hook — instead have the writer thread set an `threading.Event`
     just before calling `insert_wave`, wait on that event in the main thread, then
     `store_a._conn.commit()` to release the lock.
   - Join the thread; assert `insert_wave` succeeded (the busy handler waited out the
     lock) and both wave rows exist.
4. `test_concurrent_writer_times_out` — same setup but store B uses
   `busy_timeout_ms=100` and the main thread never commits until after the join;
   assert the thread captured `sqlite3.OperationalError`. Commit afterwards to release.

## Acceptance

```
uv run pre-commit run --all-files --hook-stage pre-commit
uv run basedpyright
uv run pytest -m "not docker" -q --cov=src/crunch --cov-fail-under=80
```

All pre-existing tests pass unmodified (the new parameter is keyword-only with a
default).

## Out of scope

- Transactions/atomicity of multi-statement operations (S03).
- Schema migrations (S04). Concurrency in the matrix executor (S01).
- Making one store instance shareable across threads (`check_same_thread=False` +
  locking) — explicitly rejected in favor of store-per-thread.
