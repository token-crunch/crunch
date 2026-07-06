# S07 — Machine-readable report output (JSON/CSV)

**Source:** IMPROVEMENTS.md #7. **Size:** M.
**Merge order:** independent; merge before S06 (which refactors `cli.py` boilerplate).

## Context (current behavior)

`report_command` (`src/crunch/cli.py:373-431`) queries counted runs, aggregates, and
writes exactly two kinds of artifact into `--out`:

- `report.md` from `render_markdown(cell_aggregates, per_task_rows(records), hygiene)`
  (`cli.py:429-430`),
- charts via `render_all_charts(cell_aggregates, out)` (`cli.py:431`).

The data feeding Markdown is structured and already computed:

- `aggregate(records) -> list[CellAggregate]` — `src/crunch/report/tables.py:122-133`;
  `CellAggregate` fields at `tables.py:33-50` (wave_id, agent, model, strategy, n,
  passed, failed, pass_rate, pass_ci_low, pass_ci_high, mean_score, mean_cost_usd,
  cost_per_resolved_usd, mean_tokens_in, mean_tokens_out, pass_variance).
- `per_task_rows(records) -> list[tuple[str, str, str, str, str, int, int]]` —
  `(wave, task, agent, model, strategy, passed, n)`, `tables.py:136-154`.
- `hygiene: Mapping[str, int]` with keys `infra_error_runs`, `needs_review_runs`,
  `flagged_tasks` (`cli.py:339-370`).

Downstream automation (dashboards, regression gates) currently has to scrape Markdown.

## Goal

A `--format` option on `crunch report` producing `report.json` and/or CSVs alongside
(or instead of) Markdown, from the same aggregates. Rendering lives in the report
package (library code never prints); `cli.py` only wires files.

## Binding interface

New module `src/crunch/report/data.py`:

```python
REPORT_SCHEMA_VERSION: int = 1

def report_payload(
    aggregates: Sequence[CellAggregate],
    per_task: Sequence[tuple[str, str, str, str, str, int, int]],
    hygiene: Mapping[str, int],
) -> dict[str, object]: ...

def render_json(payload: Mapping[str, object]) -> str: ...

def render_summary_csv(aggregates: Sequence[CellAggregate]) -> str: ...

def render_per_task_csv(
    per_task: Sequence[tuple[str, str, str, str, str, int, int]],
) -> str: ...
```

Payload shape (normative):

```json
{
  "schema_version": 1,
  "cells": [
    {"wave": "...", "agent": "...", "model": "...", "strategy": "none",
     "n": 6, "passed": 4, "failed": 2, "pass_rate": 0.6667,
     "pass_ci_low": 0.3, "pass_ci_high": 0.9, "mean_score": null,
     "mean_cost_usd": 1.23, "cost_per_resolved_usd": 1.85,
     "mean_tokens_in": 1000.0, "mean_tokens_out": 200.0, "pass_variance": 0.2667}
  ],
  "per_task": [
    {"wave": "...", "task": "...", "agent": "...", "model": "...",
     "strategy": "none", "passed": 2, "n": 3}
  ],
  "hygiene": {"infra_error_runs": 0, "needs_review_runs": 0, "flagged_tasks": 0}
}
```

- Numbers are raw floats/ints/None (JSON `null`) — **no** string formatting, no `∞`
  (contrast `_format_cost_per_resolved`, `tables.py:173-176`, which is
  Markdown-display-only). `strategy` serializes as its string value.
- `render_json` uses `json.dumps(payload, indent=2, sort_keys=False) + "\n"`; key
  order is insertion order as given above (deterministic).
- CSVs use `csv` stdlib via `io.StringIO`, header row first. `render_summary_csv`
  columns: exactly the `CellAggregate` field order above with a leading `wave` column.
  `render_per_task_csv` columns: `wave,task,agent,model,strategy,passed,n`. Empty
  string for `None` values.
- Cells/rows keep the order given by `aggregate`/`per_task_rows` (already sorted,
  `tables.py:130-133`, `tables.py:151`).

CLI (`report_command`) gains:

```python
formats: Annotated[
    list[ReportFormat] | None,
    typer.Option("--format", help="Output format (repeatable): md, json, csv."),
] = None,
```

where `ReportFormat` is a `str`-enum (`md`, `json`, `csv`) defined in
`report/data.py`. Default (`None`) means `["md"]` — current behavior unchanged.
Files written into `--out`:

- `md` → `report.md` + charts (charts remain tied to `md`, exactly as today);
- `json` → `report.json`;
- `csv` → `summary.csv` and `per_task.csv`.

Duplicate `--format` values are deduplicated, order-insensitive.

## Tasks

1. Create `src/crunch/report/data.py` per the binding interface. `report_payload`
   converts dataclasses/tuples to plain dicts (`dataclasses.asdict` is fine for
   `CellAggregate`, but rename `wave_id` → `wave` and stringify `strategy` — build
   dicts explicitly to control key names and order).
2. Wire `report_command`: compute `cell_aggregates`, `per_task`, `hygiene` once
   (already done, `cli.py:427-431`), then write per requested format. Only render
   charts when `md` is requested.
3. Layout: `src/crunch/report/*.py` is already allowlisted
   (`scripts/hooks/check_layout.py`) and in SPEC §4's tree — add one line for
   `data.py` under the `report/` entry in SPEC §4 (`SPEC.md:190-193`).
4. Update SPEC §15 (report generator, `SPEC.md:734`) and §16 (CLI reference,
   `SPEC.md:757`) with the `--format` option and the JSON schema (copy the payload
   block above).
5. Update `README.md`'s report section with a one-line example:
   `crunch report --out reports/ --format md --format json`.

## Tests

New `tests/test_report_data.py` (mirror module name per repo convention):

1. `test_payload_shape_and_key_order` — build 1–2 `CellAggregate` fixtures (reuse
   construction patterns from `tests/test_report_tables.py`); assert exact keys,
   order, `schema_version`, and that `strategy` is a plain string.
2. `test_none_serialization` — `mean_score=None`, `cost_per_resolved_usd=None` →
   JSON `null`s; CSV renders empty fields; no `∞` anywhere in JSON/CSV output.
3. `test_render_json_deterministic` — two calls on equal input produce identical
   strings ending in `\n`.
4. `test_csv_headers_and_rows` — exact header lines; row count matches input;
   round-trip parse with `csv.reader` gives back the values.

`tests/test_cli.py`:

5. `test_report_default_writes_md_only` — no `--format`: `report.md` exists,
   `report.json` does not (pins backward compatibility).
6. `test_report_json_and_csv` — `--format json --format csv`: `report.json`,
   `summary.csv`, `per_task.csv` exist, `report.md` does **not**, and no chart files
   are written; `json.loads` on the payload succeeds and `schema_version == 1`.
   Reuse the existing report-command test fixtures in `tests/test_cli.py` for seeding
   runs.

## Acceptance

```
uv run pre-commit run --all-files --hook-stage pre-commit
uv run basedpyright
uv run pytest -m "not docker" -q --cov=src/crunch --cov-fail-under=80
```

All existing report tests pass unmodified (default behavior unchanged).

## Out of scope

- Changing Markdown/chart rendering; adding new metrics; report diffing/regression
  gates (a future consumer of `report.json`); `--format html`.
