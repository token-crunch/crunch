# S01 — Concurrent matrix execution (`--concurrency N`)

**Source:** IMPROVEMENTS.md #1. **Size:** L.
**Merge order:** after S02 (store `busy_timeout`) and after S08 (progress events) if
those have merged; see "Coordination notes" below. Development can start immediately.

## Context (current behavior)

`run_matrix` in `src/crunch/matrix.py` executes matrix cells strictly sequentially:

- `expand_matrix(...)` produces a deterministic, sorted `list[MatrixCell]`
  (`matrix.py:193-210`, `_build_cells` at `matrix.py:280`).
- `run_matrix(...)` (`matrix.py:369-411`) loops `for cell in cells:`, calling
  `store.has_valid_run(key)` for `--resume` skips and `_run_cell(...)`
  (`matrix.py:341-366`) for execution. `_run_cell` calls
  `crunch.runner.execute_run(request, spec.wave, cfg, store, docker, sleep=sleep)`,
  swallows `CrunchError` into an infra-error count, and re-raises `KeyboardInterrupt`.
- The CLI command `matrix run` lives in `src/crunch/cli.py:213-255`
  (`matrix_run`), which delegates to `_execute_matrix_cli` (`cli.py:183-210`); that
  helper opens one `ResultsStore(cfg.db_path)` and one `DockerClient` for the whole
  sweep.

A sweep over tasks × agents × strategies × repeats is embarrassingly parallel: each
cell has a unique `RunKey` (`_cell_run_key`, `matrix.py:310-319`), runs in its own
Docker containers, and writes its own rows. Nothing shares mutable state between cells
except the SQLite store and the Docker daemon.

`ResultsStore` (`src/crunch/store.py:138-146`) opens a single `sqlite3.connect(db_path)`
with the default `check_same_thread=True`, so **a store instance must not be shared
across threads**. S02 adds `PRAGMA busy_timeout` so multiple connections to the same DB
wait instead of raising `database is locked`; this spec assumes that behavior at merge
time but does not implement it.

## Goal

Add an opt-in worker pool so `crunch matrix run --concurrency N` executes up to `N`
cells at once. `--concurrency 1` (the default) must preserve today's exact sequential
behavior, ordering, and outputs.

## Binding interface

In `src/crunch/matrix.py`:

```python
def run_matrix(
    spec: MatrixSpec,
    cfg: HarnessConfig,
    store: ResultsStore,
    docker: DockerClient,
    *,
    resume: bool,
    dry_run: bool,
    sleep: Callable[[float], None],
    concurrency: int = 1,
    store_factory: Callable[[], ResultsStore] | None = None,
) -> MatrixSummary: ...
```

- `concurrency=1` (default): identical code path to today — uses the passed `store`,
  sequential loop, deterministic order. No threads created.
- `concurrency > 1`: requires `store_factory` (raise
  `ConfigError("concurrency > 1 requires a store factory")` if it is `None`). Cells
  are dispatched to a `concurrent.futures.ThreadPoolExecutor(max_workers=concurrency)`.
  Threads (not processes) are correct here: cell wall-time is dominated by subprocess
  waits on the Docker CLI, which release the GIL.
- `concurrency < 1` raises `ConfigError("concurrency must be >= 1")`.

In `src/crunch/cli.py`, `matrix_run` gains:

```python
concurrency: Annotated[
    int,
    typer.Option("--concurrency", min=1, help="Number of cells to run in parallel."),
] = 1,
```

and `_execute_matrix_cli` forwards `concurrency=` plus
`store_factory=lambda: _open_worker_store(cfg.db_path)` where the factory opens a new
`ResultsStore(cfg.db_path)` and calls `init_schema()` on it. (Typer's `min=1` handles
CLI-side validation; the `ConfigError` in `run_matrix` guards library callers.)

## Tasks

1. **Refactor the sequential loop into a per-cell function.** Extract the body of the
   current `for cell in cells:` loop in `run_matrix` into a helper
   `_execute_cell(cell, spec, wave_dir, agent_configs, cfg, store, docker, sleep,
   resume) -> tuple[int, int, int, int, int]` returning
   `(executed, skipped, passed, failed, infra_error)` deltas (0/1 each). The resume
   check (`store.has_valid_run`) moves inside it so workers use their own store. Keep
   `_run_cell` as is. Mind the 60-line function limit — split helpers as needed.
2. **Sequential path.** When `concurrency == 1`, iterate cells in order calling
   `_execute_cell` with the caller-provided `store`. Behavior must be byte-identical to
   today (existing tests in `tests/test_matrix.py` must pass unmodified).
3. **Concurrent path.** When `concurrency > 1`:
   - Validate `store_factory is not None`.
   - Create the executor with `max_workers=concurrency`.
   - Give each worker thread its own `ResultsStore` from `store_factory` and its own
     `DockerClient` is NOT needed — `DockerClient` (`src/crunch/dockerio.py`) is a
     stateless subprocess wrapper; confirm it holds no mutable state and share it. Use
     `threading.local()` for the per-thread store, created lazily inside the worker
     and closed in a `finally` when the pool drains (collect the locals in a
     lock-protected list so they can all be `.close()`d after `shutdown`).
   - Submit one future per cell; aggregate the returned count tuples into
     `MatrixSummary`.
   - On `KeyboardInterrupt`, call `executor.shutdown(wait=True, cancel_futures=True)`
     and re-raise. Cells already running finish; queued cells are cancelled and are not
     counted as executed or skipped.
   - A `CrunchError` escaping `_execute_cell` is already converted to an infra count by
     `_run_cell`; any *other* exception from a future must propagate after the pool
     shuts down (fail loudly, do not swallow).
4. **CLI wiring.** Add the `--concurrency` option and the worker-store factory in
   `cli.py` per the binding interface. Update the `matrix run` docstring ("…execute a
   run matrix sequentially" → "…execute a run matrix, optionally in parallel").
5. **Docs.** In `crunch.toml.example` no change (concurrency is a CLI flag, not
   config). Add a paragraph to `README.md`'s matrix section: concurrency multiplies
   peak Docker memory/CPU (`[docker] memory`, `cpus` are per-container budgets), and
   results ordering in the DB becomes nondeterministic while report aggregation is
   order-independent.
6. **SPEC touch-ups.** SPEC §13 and §4 describe a "sequential executor"
   (`SPEC.md:670`, `SPEC.md:189`); update those two lines to mention the optional
   worker pool.

## Coordination notes (merge-time, not dev-time)

- **If S08 (progress events) is already merged**, `run_matrix` will have an
  `on_event` callback emitting per-cell start/finish events. Keep emitting them:
  call it from within `_execute_cell` on the worker thread. Document on the parameter
  that the callback must be thread-safe when `concurrency > 1` (the CLI's
  `typer.echo`-based callback is safe: single short write per call).
- **If S02 is not merged yet**, concurrent writers may raise
  `sqlite3.OperationalError: database is locked` under load. Do not work around it
  here; merge after S02.

## Tests (`tests/test_matrix.py`, `tests/test_cli.py`)

Follow the existing fixture style in `tests/test_matrix.py` (fake `HarnessConfig`,
monkeypatched `execute_run`). Add:

1. `test_run_matrix_concurrency_requires_factory` — `concurrency=2`,
   `store_factory=None` raises `ConfigError`.
2. `test_run_matrix_concurrency_invalid` — `concurrency=0` raises `ConfigError`.
3. `test_run_matrix_concurrent_counts_match_sequential` — monkeypatch
   `crunch.matrix.execute_run` with a stub that returns records with a deterministic
   per-cell status (derive status from `hash(cell.task_id) % 3` or an explicit map);
   run once with `concurrency=1` and once with `concurrency=4` against fresh DBs;
   assert both `MatrixSummary` values are equal and `total == executed + skipped`.
4. `test_run_matrix_concurrent_parallelism_observed` — stub `execute_run` blocks on a
   `threading.Barrier(2, timeout=5)`; with `concurrency=2` and ≥2 cells the barrier
   releases (proves ≥2 cells in flight). Guard with a generous timeout so a regression
   fails rather than hangs.
5. `test_run_matrix_concurrent_worker_stores_closed` — `store_factory` returns stores
   recorded in a list; after `run_matrix` returns, every recorded store's connection is
   closed (attempting `store.query_runs()` raises `sqlite3.ProgrammingError`).
6. CLI: `test_matrix_run_concurrency_flag` — invoke `matrix run --concurrency 2
   --dry-run` via `typer.testing.CliRunner`; dry-run output unchanged (plan printing
   never parallelizes).

No test may use Docker or the network; `execute_run` is always stubbed.

## Acceptance

```
uv run pre-commit run --all-files --hook-stage pre-commit
uv run basedpyright
uv run pytest -m "not docker" -q --cov=src/crunch --cov-fail-under=80
```

Plus: existing `tests/test_matrix.py` tests pass **unmodified** (sequential behavior
frozen).

## Out of scope

- Modifying `ResultsStore` internals (S02/S03/S04 own `store.py`).
- Progress output (S08), process-based parallelism, cross-machine dispatch,
  a global Docker resource budget/scheduler.
