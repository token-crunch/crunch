# S05 — Single implementation of the "latest attempt" rule

**Source:** IMPROVEMENTS.md #5. **Size:** M.
**Merge order:** last of the `store.py` group (S02 → S04 → S03 → S05); before S06
(which reshuffles `cli.py` boilerplate). No development-time dependencies.

## Context (current behavior)

The rule "for each run key, only the highest-numbered attempt counts" exists twice
with **subtly different semantics**:

1. **SQL**, in `_COUNTED_RUNS_SQL` (`src/crunch/store.py:86-106`), used by
   `ResultsStore.counted_runs` (`store.py:379-417`): a self-join on
   `MAX(attempt)` grouped by `(wave_id, task_id, agent, model, context_strategy,
   run_index, harness_version)`, where the grouping **excludes** rows with status
   `infra_error`/`needs_review` before taking the max, and the outer query filters
   flagged tasks. This answers: *latest countable attempt per key*.
2. **Python**, `_latest_runs` + `_run_key` in `src/crunch/cli.py:317-336`, used by
   `_hygiene_counts` (`cli.py:339-370`): a dict keyed by `RunKey` keeping the record
   with the highest `attempt`, over **all** statuses. This answers: *latest attempt
   per key, period* — needed so hygiene can count keys whose latest attempt is
   `infra_error` or `needs_review`.

Both implement "group by run key, keep max attempt"; only the status filter differs.
Two copies of the grouping/max logic will drift (e.g. if a column is added to the run
key).

## Goal

One implementation of the latest-attempt selection, in the store, parameterized by
excluded statuses. `cli.py` loses its private copy. A shared test pins the rule.

## Binding interface

In `src/crunch/store.py`:

```python
def _latest_runs_sql(exclude_statuses: Sequence[RunStatus]) -> str:
    """SELECT prefix picking, per run key, the row with the highest attempt.

    Grouping ignores rows whose status is in exclude_statuses. Ends with 'WHERE '
    so callers append filter clauses.
    """

class ResultsStore:
    def latest_runs(
        self,
        *,
        waves: Sequence[str] = (),
        agents: Sequence[str] = (),
        models: Sequence[str] = (),
        strategies: Sequence[ContextStrategy] = (),
    ) -> list[RunRecord]:
        """Latest attempt per run key across ALL statuses, with optional filters."""
```

- `_latest_runs_sql` generalizes today's `_COUNTED_RUNS_SQL`: same join/shape, but the
  inner `WHERE status NOT IN (...)` is built from `exclude_statuses` (empty sequence →
  no status filter in the inner query) with matching placeholders. The tasks join /
  `t.flagged = 0` clause stays specific to `counted_runs` (hygiene must see flagged
  tasks), so the tasks join moves into `counted_runs`'s query text or the builder
  takes an `include_tasks_join: bool` parameter — implementer's choice, but
  `counted_runs` results must be byte-identical to today.
- `counted_runs` is reimplemented on the builder with
  `exclude_statuses=(RunStatus.INFRA_ERROR, RunStatus.NEEDS_REVIEW)` and keeps its
  exact current signature, filters, and `ORDER BY r.started_at`.
- `latest_runs` uses `exclude_statuses=()`, the same optional filters as `query_runs`
  (reuse `_in_clause`, `store.py:81-83`), and `ORDER BY started_at`.
- `_COUNTED_RUNS_SQL` the module constant is deleted (superseded by the builder).

In `src/crunch/cli.py`:

- Delete `_run_key` (`cli.py:317-326`) and `_latest_runs` (`cli.py:329-336`).
- `_hygiene_counts` (`cli.py:339-370`) calls
  `store.latest_runs(waves=..., agents=..., models=..., strategies=...)` instead of
  `store.query_runs(...)` + `_latest_runs(...)`. The rest of its logic (flagged-pair
  exclusion, infra/needs-review counting, flagged task totals) is unchanged, except:
  `wave_ids = waves or tuple({record.wave_id for record in all_runs})` (`cli.py:364`)
  loses its `all_runs` source — derive it from the `latest` list instead
  (`{record.wave_id for record in latest}`), which is equivalent because latest-attempt
  selection never drops a wave that has any run.

## Tasks

1. Implement `_latest_runs_sql` in `store.py`, rewrite `counted_runs` on top of it,
   delete `_COUNTED_RUNS_SQL`. Watch parameter ordering: the excluded statuses bind
   inside the subquery **before** the outer filter params (see current call at
   `store.py:413-416`).
2. Add `ResultsStore.latest_runs` per the binding interface.
3. Update `cli.py` per the binding interface (delete the two helpers, rewire
   `_hygiene_counts`).
4. Update SPEC §12/§15 if they mention the counted-runs rule (search SPEC.md for
   "attempt") so wording matches the single implementation.

## Tests

`tests/test_store.py` — the shared rule test:

1. `test_latest_attempt_rule_shared` — seed one wave/task with a run key having
   attempts 1 (`infra_error`), 2 (`failed`), 3 (`infra_error`); plus a second key with
   a single `passed` attempt 1. Assert:
   - `latest_runs()` returns attempt 3 for key 1 (all statuses considered) and
     attempt 1 for key 2;
   - `counted_runs()` returns attempt 2 for key 1 (highest *countable*) and attempt 1
     for key 2.
   This single test pins the semantic difference that previously lived in two files.
2. `test_latest_runs_filters` — filters by wave/agent/model/strategy behave like
   `query_runs` filters (reuse the seeding helpers already in `tests/test_store.py`).
3. `test_counted_runs_unchanged` — keep all existing `counted_runs` tests passing
   unmodified; add one only if flagged-task exclusion isn't already covered.

`tests/test_cli.py`:

4. Existing report/hygiene CLI tests must pass unmodified (they pin
   `_hygiene_counts` behavior end-to-end). Add
   `test_hygiene_counts_latest_infra_error` if not already covered: a key whose
   latest attempt is `infra_error` increments `infra_error_runs` even though an older
   attempt `passed`.

## Acceptance

```
uv run pre-commit run --all-files --hook-stage pre-commit
uv run basedpyright
uv run pytest -m "not docker" -q --cov=src/crunch --cov-fail-under=80
```

`counted_runs` output byte-identical for existing tests; `grep -n "_latest_runs\|_run_key" src/crunch/cli.py` returns nothing.

## Out of scope

- Changing what "countable" means (status set, flag handling).
- CLI boilerplate refactor (S06) — do not touch command bodies beyond
  `_hygiene_counts`.
