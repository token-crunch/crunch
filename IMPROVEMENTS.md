# Improvement Suggestions

Ten concrete improvements for the `crunch` benchmark harness, grounded in the
current code. Each item notes the motivation and where in the codebase it
applies.

> Each suggestion has been expanded into a self-contained, independently
> implementable specification under [`specs/`](specs/README.md) (S01–S10),
> including binding interfaces, exact tasks, tests, and a merge-order /
> conflict matrix for parallel implementation.

## 1. Run matrix cells concurrently

`run_matrix` executes cells one at a time (`for cell in cells:` in
`src/crunch/matrix.py`). A benchmark sweep over many tasks × agents × repeats is
the dominant cost of the tool and is embarrassingly parallel. Add a
`--concurrency N` option that dispatches cells across a worker pool (bounded by
Docker CPU/memory budget), keeping `--concurrency 1` as the default for
reproducible ordering. This is likely the single biggest wall-clock win.

## 2. Make `ResultsStore` safe for concurrent writers

`ResultsStore.__init__` opens a single `sqlite3.connect(db_path)` with the
default `check_same_thread=True` and sets `journal_mode=WAL`, but never sets
`busy_timeout`. Under concurrency (see #1) or two `crunch` processes sharing a
DB, writers will raise `database is locked` immediately instead of waiting. Add
`PRAGMA busy_timeout=<ms>`, and either pass `check_same_thread=False` with an
explicit lock or open a connection per worker thread.

## 3. Wrap multi-statement writes in explicit transactions

Nearly every mutating method (`insert_wave`, `set_wave_status`, `insert_run`,
`upsert_task`, `flag_task`) issues one statement and immediately calls
`self._conn.commit()` in `src/crunch/store.py`. Operations that logically belong
together (e.g. a freeze that upserts many tasks) are not atomic — a crash
mid-loop leaves a partially frozen wave. Expose a transaction context manager on
the store and commit once per logical operation.

## 4. Add a real schema-migration path

`init_schema` only understands `user_version` 0 (create) and 1 (accept), and
raises `WaveStateError` on anything else (`src/crunch/store.py:148`). The moment
the schema changes, every existing database becomes unopenable with no upgrade
route. Introduce an ordered list of migration steps keyed by `user_version` so
`init_schema` can walk an old DB forward instead of rejecting it.

## 5. Eliminate the duplicated "latest attempt" logic

The "keep only the highest-attempt run per key" rule is implemented twice: once
in SQL inside `_COUNTED_RUNS_SQL` (`src/crunch/store.py`) and again in Python as
`_latest_runs` in `src/crunch/cli.py`. Two copies of the same semantics will
drift. Consolidate on one implementation (ideally a single store method both
call sites use) and cover it with a shared test.

## 6. Collapse per-command CLI boilerplate

Almost every command repeats the same three lines:
`cfg = load_config(config or _default_config_path())`, then
`with ResultsStore(cfg.db_path) as store:` / `store.init_schema()`
(see `db_init`, `task_flag`, `wave_create`, `wave_freeze`, `report_command`,
etc. in `src/crunch/cli.py`). Factor this into a small helper/dependency (e.g. a
context manager that yields an initialized store) to cut repetition and make the
`--config` handling consistent in one place.

## 7. Emit machine-readable report output alongside Markdown

`report_command` writes only `report.md` plus charts (`src/crunch/cli.py:430`).
Downstream automation (dashboards, regression gates, CI comparisons) needs
structured data, not scraped Markdown. Add a `--format json`/`--format csv`
option (or always write a sibling `report.json`) containing the same cell
aggregates and per-task rows that feed `render_markdown`.

## 8. Add progress reporting to long matrix runs

`matrix run` prints nothing until the entire sweep finishes, then emits a single
summary line (`src/crunch/cli.py:251`). For a run that takes hours this looks
hung. Print per-cell start/finish lines (task, agent, model, status) or a
progress counter as cells complete, gated behind a `--quiet` flag for CI logs.

## 9. Use exponential backoff for infra retries

Config exposes a single `backoff_seconds` constant
(`src/crunch/config.py:82`, default 30) used between infra-error retries. A
fixed delay retries transient Docker/API failures too aggressively or too
slowly. Switch to capped exponential backoff (e.g. base × 2^attempt with a
ceiling) and rename/add config keys accordingly, keeping the current value as
the base.

## 10. Broaden test coverage beyond the echo agent

The coverage gate is 80% and the Docker integration job runs only the echo agent
end-to-end (`.github/workflows/ci.yml`). The real adapters
(`claude_code.py`, `codex_cli.py`, `opencode.py`) are the parts most likely to
break against upstream CLI changes. Add fixture-driven parsing tests for each
adapter's transcript/token extraction (some fixtures already exist under
`tests/fixtures/transcripts/`) and consider a mutation-testing pass on the
scoring/aggregation code to check the suite actually catches regressions.
