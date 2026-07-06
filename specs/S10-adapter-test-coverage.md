# S10 — Adapter edge-case fixtures and aggregation test hardening

**Source:** IMPROVEMENTS.md #10 — **scoped against current tests**. **Size:** M.
**Merge order:** independent (touches only tests/fixtures + optional tool config);
merge any time.

## Context (current state — partly ahead of IMPROVEMENTS.md)

IMPROVEMENTS.md #10 asks for "fixture-driven parsing tests for each adapter". Those
already exist:

- `tests/test_agent_claude_code.py` — 7 tests against
  `tests/fixtures/transcripts/claude_code_stream.jsonl` (happy path, garbage stdout,
  one-bad-line tolerance, build_command flags, context targets, config/registry).
- `tests/test_agent_codex_cli.py` — 6 tests against `codex_exec.jsonl`.
- `tests/test_agent_opencode.py` — 7 tests against `opencode_run.log` and
  `opencode_run_no_tokens.log` (usage-incomplete case covered for opencode only).

What is missing:

1. **One happy-path fixture per adapter** means upstream format drift in less-common
   shapes goes unnoticed: missing/duplicate usage events, truncated final line
   (container killed mid-write), unknown event types, empty-but-valid transcripts.
   Parsers: `ClaudeCodeAdapter.parse_transcript`
   (`src/crunch/agents/claude_code.py:254` + `_parse_stream_event` at `:192`,
   `_usage_from_result` at `:88`), `CodexCliAdapter.parse_transcript`
   (`src/crunch/agents/codex_cli.py:202`, `_parse_codex_event` at `:154`,
   `_usage_from_codex` at `:46`), `OpencodeAdapter.parse_transcript`
   (`src/crunch/agents/opencode.py:192`, `_parse_opencode_event` at `:139`). All
   return a `Trajectory` (`src/crunch/models.py:88-93`) whose `TokenUsage.complete`
   flag (`models.py:71-76`) drives cost fallback in `resolve_cost`
   (`src/crunch/pricing.py`).
2. **Scoring/aggregation tests are example-based only** (`tests/test_report_tables.py`,
   7 tests) for `wilson_interval`, `aggregate`, `per_task_rows`
   (`src/crunch/report/tables.py:53-154`). Boundary and invariant coverage is thin —
   a sign-flip or swapped bound in `wilson_interval` could survive.

The CI coverage gate is 80% (`.github/workflows/ci.yml:23`); this spec raises test
*quality* without touching the gate.

## Goal

Behavior-pinning tests only — **zero production-code changes**. If a new test reveals
an actual parsing crash (e.g. truncated line raising instead of degrading), do NOT fix
it in this spec: mark the test with the observed current behavior and file the finding
in the PR description. Pinning current behavior is the deliverable.

## Tasks

### 1. New transcript fixtures (`tests/fixtures/transcripts/`)

Derive each from the existing fixture of the same adapter (copy + edit; keep them
small). Naming: `<adapter>_<variant>.<ext>` matching existing conventions.

- `claude_code_no_result.jsonl` — the existing stream minus its final `result` event
  → expected: events parsed, `usage.complete is False` (verify against
  `_usage_from_result` semantics; if current behavior differs, pin what it does).
- `claude_code_truncated.jsonl` — the existing stream with the last line cut mid-JSON
  (no trailing newline) → expected: bad line tolerated like the existing
  one-bad-line test, or the documented parse error — pin whichever happens.
- `claude_code_multiple_results.jsonl` — two `result` events with different token
  counts → pin which one wins.
- `codex_exec_no_usage.jsonl` — remove the `turn_completed` usage payload → pin
  `usage.complete` outcome.
- `codex_exec_unknown_items.jsonl` — insert items whose `item_type` is unknown
  (`_item_type`, `codex_cli.py:79-84`) → parser skips them, event count pinned.
- `opencode_run_truncated.log` — cut the final line mid-JSON → pin behavior.

### 2. New adapter tests

Add to the existing three test modules, one test per fixture above, asserting the
full `Trajectory` surface: `len(events)`, first/last event `kind`/`content`
(`EventKind`, `models.py:43-49`), exact `TokenUsage` numbers including `complete`,
`reported_cost_usd`, `turns`. Use the existing tests in the same file as style
templates (they already write fixtures through `tmp_path` where mutation is needed).

Also add, per adapter, `test_empty_stdout_raises` if not present: an empty file →
pinned exception type (`AgentInvocationError` per `src/crunch/errors.py:30-31` if
that's what happens — check).

### 3. Aggregation hardening (`tests/test_report_tables.py`)

- `test_wilson_interval_bounds` — parametrized over `(passes, n)` in
  `{(0,0), (0,1), (1,1), (5,10), (10,10), (1,1000)}`: assert
  `0.0 <= low <= p_hat <= high <= 1.0` (with `p_hat = passes/n` when `n > 0`),
  `(0,0) → (0.0, 1.0)`, and interval width shrinks as `n` grows for fixed ratio
  (compare `(1,10)` vs `(10,100)`).
- `test_aggregate_rejects_excluded_status` — `infra_error` / `needs_review` records
  raise `ValueError` (pins `_validate_counted`, `tables.py:65-68`) — extend the
  existing test if partial.
- `test_cost_per_resolved_none_when_no_passes` and
  `test_cost_per_resolved_counts_failed_cost` — the numerator is the cost of **all**
  runs, not just passed ones (`tables.py:96,111`) — pin this deliberate semantic.
- `test_pass_variance_extremes` — all-pass and all-fail cells → 0.0; single run → 0.0
  (`_pass_variance`, `tables.py:77-80`).
- `test_aggregate_single_pass_single_fail_hand_computed` — one 2-run cell with known
  score/cost/tokens; assert every `CellAggregate` field against hand-computed values
  (the "mutation-catcher": any operator flip in `_aggregate_cell` breaks it).

### 4. Mutation-testing (documentation only, no CI gate)

Add a "Mutation testing (optional)" subsection to `README.md`'s development/testing
section documenting a local pass over the scoring code, e.g.:

```
uvx mutmut run --paths-to-mutate src/crunch/report/tables.py
uvx mutmut results
```

State the expectation (surviving mutants in `tables.py` should be reviewed and either
killed with a test or noted). Do **not** add mutmut to `pyproject.toml` dependencies
and do not wire it into CI — it is a periodic manual audit. (`uvx` runs it without a
project dep; layout hook allows README edits.)

## Files touched

`tests/test_agent_claude_code.py`, `tests/test_agent_codex_cli.py`,
`tests/test_agent_opencode.py`, `tests/test_report_tables.py`,
`tests/fixtures/transcripts/*` (6 new files), `README.md`. Nothing under `src/`.

## Acceptance

```
uv run pre-commit run --all-files --hook-stage pre-commit
uv run basedpyright
uv run pytest -m "not docker" -q --cov=src/crunch --cov-fail-under=80
```

Plus: `git diff --stat main -- src/` is empty (no production changes), and every new
test asserts concrete values (no bare `assert result is not None` smoke tests).

## Out of scope

- Fixing any parser bug found (report it; separate change).
- New adapters, live-CLI integration tests, Docker-marked tests, changing the
  coverage threshold, adding mutmut as a dependency or CI job.
