# S04 — Ordered schema-migration path

**Source:** IMPROVEMENTS.md #4. **Size:** M.
**Merge order:** within the `store.py` group, after S02 (S02 → S04 → S03 → S05). No
development-time dependencies.

## Context (current behavior)

`ResultsStore.init_schema` (`src/crunch/store.py:148-155`):

```python
def init_schema(self) -> None:
    version = self._conn.execute("PRAGMA user_version").fetchone()[0]
    if version == 0:
        self._conn.executescript(_SCHEMA_DDL)
        self._conn.execute("PRAGMA user_version=1")
        self._conn.commit()
    elif version != 1:
        raise WaveStateError(f"unsupported database schema version: {version}")
```

Only versions 0 (create everything from `_SCHEMA_DDL`, `store.py:15-67`) and 1
(accept) are understood. The first schema change would strand every existing
`results.db` with no upgrade path. Every CLI command calls `init_schema()` right after
opening the store (see e.g. `src/crunch/cli.py:69-70`), so this function is the single
choke point where migrations belong.

## Goal

Replace the two-branch check with an ordered migration list keyed by `user_version`,
so an old database is walked forward step by step, and a database *newer* than the
code is rejected loudly.

## Binding interface

In `src/crunch/store.py`:

```python
Migration = Callable[[sqlite3.Connection], None]

def _migration_0001_initial(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA_DDL)

_MIGRATIONS: tuple[Migration, ...] = (_migration_0001_initial,)

SCHEMA_VERSION: int = len(_MIGRATIONS)
```

Contract (state it in comments/docstrings so future editors follow it):

- `user_version == N` means migrations `_MIGRATIONS[:N]` have been applied.
- The list is **append-only**: existing entries are frozen forever; a schema change is
  a new function appended to the tuple (never an edit of `_SCHEMA_DDL` for released
  versions — new migrations use `ALTER TABLE`/`CREATE TABLE` statements).
- `init_schema()`:
  - reads `PRAGMA user_version` as `current`;
  - if `current > SCHEMA_VERSION`, raises
    `WaveStateError(f"database schema version {current} is newer than this crunch ({SCHEMA_VERSION}); upgrade crunch")`;
  - applies each pending migration `i` in `range(current, SCHEMA_VERSION)` and sets
    `PRAGMA user_version={i + 1}` + `commit()` **after each step**, so a crash between
    steps leaves a consistent, resumable intermediate version;
  - is a no-op when `current == SCHEMA_VERSION`.
- `init_schema()` remains idempotent and keeps its `-> None` signature — all call
  sites in `cli.py` are untouched.

## Tasks

1. Implement `Migration`, `_migration_0001_initial`, `_MIGRATIONS`, `SCHEMA_VERSION`,
   and the new `init_schema` walk per the binding interface. Keep `_SCHEMA_DDL`
   exactly as is (it *is* migration 1).
2. Export `SCHEMA_VERSION` (module-level, public). Do not rename `_SCHEMA_DDL`.
3. Add a **worked example** as a comment above `_MIGRATIONS`, showing what migration
   0002 would look like (`ALTER TABLE runs ADD COLUMN ...` + append), so the next
   schema change follows the pattern instead of editing `_SCHEMA_DDL`.
4. Update SPEC §12 (`SPEC.md:598` region, which documents the store) with a short
   "Schema migrations" paragraph stating the `user_version` contract.

## Tests (`tests/test_store.py`)

1. `test_fresh_db_migrates_to_current_version` — new store + `init_schema()`;
   `PRAGMA user_version` equals `SCHEMA_VERSION`; existing behavior (insert wave/task/
   run) works. (Largely covered by existing tests; assert the version explicitly.)
2. `test_init_schema_idempotent` — calling `init_schema()` twice is a no-op (no
   exception; version unchanged).
3. `test_newer_db_rejected` — on a fresh file DB, execute
   `PRAGMA user_version=99`, commit, then `init_schema()` raises `WaveStateError`
   mentioning `99`.
4. `test_partial_migration_resumes` — simulate an interrupted upgrade: monkeypatch a
   temporary two-entry migration tuple
   (`monkeypatch.setattr(crunch.store, "_MIGRATIONS", (...))` with migration 2 being
   e.g. `CREATE TABLE extra (id INTEGER PRIMARY KEY)` — and patch `SCHEMA_VERSION`
   accordingly, or better: make `init_schema` read `len(_MIGRATIONS)` at call time so
   only one patch is needed; choose the call-time read and drop the constant from the
   hot path, keeping `SCHEMA_VERSION` as a convenience alias for external readers).
   Steps: apply only migration 1 (patch list to length 1), reopen with the length-2
   list, `init_schema()`, assert `user_version == 2` and the `extra` table exists.
5. `test_migration_step_failure_preserves_progress` — with a patched length-2 list
   whose second migration raises `sqlite3.OperationalError`, `init_schema()` raises,
   but `user_version` is still `1` and the v1 tables remain usable.

Note for test 4/5: if patching module globals fights `basedpyright` strict mode, add a
small seam instead — a private `_pending_migrations(current: int) ->
Sequence[Migration]` function that tests monkeypatch; keep the public surface as
specified.

## Acceptance

```
uv run pre-commit run --all-files --hook-stage pre-commit
uv run basedpyright
uv run pytest -m "not docker" -q --cov=src/crunch --cov-fail-under=80
```

All pre-existing tests pass unmodified; a database created by current `main` opens
cleanly with the new code (covered by test 1 since both are version 1).

## Out of scope

- Any actual schema change (no migration 0002 ships in this spec).
- Downgrade support; multi-process migration locking (S02's busy_timeout plus the
  per-step commit is sufficient); transactions API (S03).
