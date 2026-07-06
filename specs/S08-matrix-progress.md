# S08 — Per-cell progress reporting for `matrix run`

**Source:** IMPROVEMENTS.md #8. **Size:** M.
**Merge order:** before S01 (concurrency) — S01 keeps emitting these events from
worker threads; before S06 (CLI boilerplate). No development-time dependencies.

## Context (current behavior)

`crunch matrix run` prints nothing while executing. `run_matrix`
(`src/crunch/matrix.py:369-411`) loops over cells silently — library modules are
forbidden from printing (SPEC §18.4; `cli.py` is the only module allowed to
`print()`/echo). The CLI (`matrix_run`, `src/crunch/cli.py:213-255`) emits a single
summary line after the entire sweep (`cli.py:251-255`):

```
matrix complete: total=… executed=… skipped=… passed=… failed=… infra_error=…
```

A sweep of hundreds of cells at minutes-per-cell looks hung for hours. The
`--dry-run` path already prints a per-cell plan (`_echo_matrix_plan`,
`cli.py:176-180`); the live path needs the equivalent as cells start/finish.

## Goal

`run_matrix` reports per-cell lifecycle through an injected callback (keeping the
no-print rule); the CLI renders start/finish/skip lines, suppressible with `--quiet`.

## Binding interface

In `src/crunch/matrix.py`:

```python
class CellOutcome(enum.StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    INFRA_ERROR = "infra_error"

@dataclass(frozen=True, slots=True)
class MatrixEvent:
    kind: Literal["start", "finish", "skip"]
    index: int          # 1-based position in the expanded cell list
    total: int          # len(cells)
    cell: MatrixCell
    outcome: CellOutcome | None   # set iff kind == "finish"

MatrixProgress = Callable[[MatrixEvent], None]

def run_matrix(
    spec: MatrixSpec,
    cfg: HarnessConfig,
    store: ResultsStore,
    docker: DockerClient,
    *,
    resume: bool,
    dry_run: bool,
    sleep: Callable[[float], None],
    on_event: MatrixProgress | None = None,
) -> MatrixSummary: ...
```

Emission rules:

- `on_event=None` (default): zero overhead, no events — existing callers unaffected.
- Per cell, in order: `skip` (if resume-skipped, no start/finish), else `start` then
  `finish` with the outcome derived from `_run_cell`'s counts
  (`matrix.py:341-366`): passed→`PASSED`, failed→`FAILED`, infra (including swallowed
  `CrunchError`)→`INFRA_ERROR`.
- `dry_run=True` emits nothing.
- Exceptions from the callback propagate (a broken callback should fail loudly, not
  silently corrupt accounting).
- Document on `on_event`: *must be thread-safe if a future concurrent executor calls
  it from worker threads* (coordination note for S01: when parallelizing, emit
  `start`/`finish` from the worker; `index` then reflects submission order, and
  interleaving is expected).

In `src/crunch/cli.py`, `matrix_run` gains:

```python
quiet: Annotated[
    bool,
    typer.Option("--quiet", help="Suppress per-cell progress lines."),
] = False,
```

Rendering (via a private `_matrix_progress_line(event: MatrixEvent) -> str` and
`typer.echo`):

```
[  3/120] start  task-a claude-code claude-sonnet-5 agents_md r0
[  3/120] passed task-a claude-code claude-sonnet-5 agents_md r0
[  4/120] skip   task-b claude-code claude-sonnet-5 agents_md r0
```

Format: `[{index:>Nd}/{total}]` with `N = len(str(total))`, then the kind (`start`) or
the outcome value (`passed`/`failed`/`infra_error`) for finish events, then
`task agent model strategy r{run_index}` (same field order as `_echo_matrix_plan`,
`cli.py:176-180`). Progress lines go to **stdout** via `typer.echo` (they are the
command's primary live output, and the final summary already uses stdout). `--quiet`
passes `on_event=None`. The final summary line is printed in both modes (unchanged).

## Tasks

1. Add `CellOutcome`, `MatrixEvent`, `MatrixProgress` to `matrix.py`. Emit events in
   the `run_matrix` loop per the rules above. `_run_cell` currently returns a
   `(passed, failed, infra)` count tuple — map it to the outcome where the loop
   consumes it; do not change `_run_cell`'s signature.
2. Wire `--quiet` and the renderer into `matrix_run` / `_execute_matrix_cli`
   (`cli.py:183-210`): `_execute_matrix_cli` gains an
   `on_event: MatrixProgress | None` parameter it forwards to `run_matrix`.
3. Update the `matrix run` docstring and SPEC §16 (CLI reference, `SPEC.md:757`) with
   `--quiet`; note in SPEC §13 that the executor reports per-cell progress via
   callback.
4. `README.md`: mention that `matrix run` now streams progress and CI logs can use
   `--quiet`.

## Tests

`tests/test_matrix.py` (reuse existing fixtures/stubbed `execute_run`):

1. `test_run_matrix_emits_start_finish_in_order` — 2×1 cells, collect events in a
   list; assert sequence `[start(1), finish(1), start(2), finish(2)]`, `total` correct
   on every event, outcomes match the stubbed statuses.
2. `test_run_matrix_emits_skip_for_resumed_cells` — pre-insert a valid run for one
   cell, `resume=True`; that cell yields exactly one `skip` event and no
   start/finish; summary counts unchanged from current behavior.
3. `test_run_matrix_no_callback_no_events` — `on_event=None` runs clean (smoke;
   existing tests already cover, keep them unmodified).
4. `test_run_matrix_dry_run_emits_nothing` — callback + `dry_run=True` → empty list.
5. `test_run_matrix_infra_outcome` — stub raises `CrunchError`; finish event has
   `CellOutcome.INFRA_ERROR`.

`tests/test_cli.py`:

6. `test_matrix_run_progress_lines` — CliRunner invocation (reuse the existing
   `matrix run` test setup); stdout contains `] start ` and a finish line with the
   stubbed outcome before the `matrix complete:` summary.
7. `test_matrix_run_quiet` — with `--quiet`, stdout contains the summary line and no
   `] start ` lines.

## Acceptance

```
uv run pre-commit run --all-files --hook-stage pre-commit
uv run basedpyright
uv run pytest -m "not docker" -q --cov=src/crunch --cov-fail-under=80
```

Existing `test_matrix.py` / `test_cli.py` tests pass unmodified (default summary
behavior intact; `on_event` defaulted).

## Out of scope

- Concurrency (S01), spinners/TTY detection/ANSI, ETA estimation, logging framework
  integration, per-cell timing in the output (add later via `MatrixEvent` extension).
