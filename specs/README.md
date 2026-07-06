# specs/ — Improvement Specifications (S01–S10)

Each file in this directory expands one item from `IMPROVEMENTS.md` into a
**self-contained** specification. A spec assumes no knowledge beyond its own text plus
the repository at current `main`: it restates the relevant current behavior with exact
file/line references, gives binding interfaces, numbered implementation tasks, required
tests, and acceptance commands. Each spec is sized for a single competent implementing
agent working alone on its own branch.

## How to implement a spec

1. Branch from the latest `main`: `git checkout -b feat/<spec-id>-<slug> main`.
2. Follow the spec's **Tasks** section in order. The **Binding interface** section is
   normative — public signatures that differ fail acceptance.
3. Run the acceptance commands in the spec's **Acceptance** section; all must pass.
4. Commit with conventional-commit messages. The commit-msg hook
   (`scripts/hooks/check_commit_msg.py`) only accepts task IDs of the form `Tnn`, so
   use the spec's task-ID alias from the index below and mention the spec ID in the
   subject, e.g. `feat(T29): transaction context manager on ResultsStore (S03)`.

## Ground rules (apply to every spec; not repeated per file)

- Setup: `uv sync --all-groups && uv run pre-commit install --hook-type pre-commit
  --hook-type commit-msg`.
- Gates (see `GUARDRAILS.md`): `basedpyright` strict, `ruff` (0.15.20), all pre-commit
  hooks, files ≤ 500 lines, functions ≤ 60 lines, no `TODO`/`FIXME` markers, no bare
  `except`, no `time.sleep` outside injected callables.
- Library modules never `print()` and never call `sys.exit()` — only `src/crunch/cli.py`
  does (SPEC §18.4). New user-facing output therefore goes through callbacks or return
  values that `cli.py` renders.
- Every public function/method fully type-annotated; dataclasses are
  `@dataclass(frozen=True, slots=True)` unless a spec says otherwise.
- Tests live in `tests/test_<module>.py`, must not require Docker or the network unless
  marked `@pytest.mark.docker`. Coverage gate: `pytest -m "not docker" --cov=src/crunch
  --cov-fail-under=80`.
- New files must be inside the SPEC §4 layout (enforced by
  `scripts/hooks/check_layout.py`). If a spec adds a file location, it says so
  explicitly and includes updating SPEC §4 + the hook allowlist in its tasks.

## Spec index

| Spec | Task-ID alias | Title | Source | Size |
|---|---|---|---|---|
| [S01](S01-concurrent-matrix.md) | T27 | Concurrent matrix execution (`--concurrency N`) | IMPROVEMENTS #1 | L |
| [S02](S02-store-concurrent-writers.md) | T28 | `ResultsStore` safe for concurrent writers | IMPROVEMENTS #2 | S |
| [S03](S03-store-transactions.md) | T29 | Explicit transactions on `ResultsStore` | IMPROVEMENTS #3 | M |
| [S04](S04-schema-migrations.md) | T30 | Ordered schema-migration path | IMPROVEMENTS #4 | M |
| [S05](S05-latest-attempt-consolidation.md) | T31 | Single "latest attempt" implementation | IMPROVEMENTS #5 | M |
| [S06](S06-cli-store-helper.md) | T32 | Collapse per-command CLI boilerplate | IMPROVEMENTS #6 | M |
| [S07](S07-machine-readable-report.md) | T33 | JSON/CSV report output | IMPROVEMENTS #7 | M |
| [S08](S08-matrix-progress.md) | T34 | Per-cell progress reporting for `matrix run` | IMPROVEMENTS #8 | M |
| [S09](S09-capped-backoff.md) | T35 | Cap the exponential infra-retry backoff | IMPROVEMENTS #9 | S |
| [S10](S10-adapter-test-coverage.md) | T36 | Adapter edge-case fixtures + aggregation hardening | IMPROVEMENTS #10 | M |

The aliases T27–T36 extend the TASKS.md numbering (which ends at T26) and exist so
implementation commits satisfy the commit-msg hook.

Two specs deliberately deviate from the wording of `IMPROVEMENTS.md` because the code
moved on: the runner **already** uses exponential backoff (`src/crunch/runner.py:94`),
so S09 adds the missing cap; and fixture-driven adapter parsing tests **already exist**
(`tests/test_agent_*.py`), so S10 broadens them to edge cases and hardens
aggregation tests.

## Parallelization: files touched and conflicts

All ten specs branch from the same `main` and can be **developed** simultaneously.
Conflicts only appear at merge time, where two specs edit the same file:

| Spec | Source files touched | Test files touched |
|---|---|---|
| S01 | `matrix.py`, `cli.py` (matrix_run) | `test_matrix.py`, `test_cli.py` |
| S02 | `store.py` (`__init__` only) | `test_store.py` |
| S03 | `store.py` (mutators + new method), `wave.py` | `test_store.py`, `test_wave.py` |
| S04 | `store.py` (`init_schema` only) | `test_store.py` |
| S05 | `store.py` (query section), `cli.py` (`_latest_runs`, `_hygiene_counts`) | `test_store.py`, `test_cli.py` |
| S06 | `cli.py` (every command) | `test_cli.py` |
| S07 | `report/data.py` (new), `cli.py` (report_command), SPEC §4 + layout hook | `test_report_data.py` (new), `test_cli.py` |
| S08 | `matrix.py` (run loop), `cli.py` (matrix_run) | `test_matrix.py`, `test_cli.py` |
| S09 | `config.py`, `runner.py`, `crunch.toml.example`, `SPEC.md` §17.4/§18 | `test_config.py`, `test_runner.py` |
| S10 | none (tests/fixtures only), `pyproject.toml` (optional mutmut config) | `test_agent_*.py`, `test_report_tables.py`, new fixtures |

**Conflict groups** (edit overlapping regions; merge in the listed order, rebasing each
branch on the previous merge):

- `store.py`: S02 → S04 → S03 → S05. Different regions (`__init__`, `init_schema`,
  mutators, query helpers) — rebases are mechanical.
- `matrix.py` run loop: **S08 → S01**. S08 introduces the per-cell event callback; S01
  parallelizes the loop and must keep emitting S08's events from workers (each spec
  contains a coordination note for whichever lands second).
- `cli.py`: S06 rewrites the config/store boilerplate in every command, so **merge S06
  last** of {S01, S05, S06, S07, S08} and rebase it over the others.

Suggested overall merge order: `S02, S09, S10, S04 → S03, S05, S07 → S08 → S01 → S06`.

Specs never depend on each other's *code* at development time, with one exception:
S01 (concurrency) assumes S02's `busy_timeout` for robustness under concurrent writes.
S01 can still be developed and tested in parallel (its unit tests use a worker-local
store per thread), but must be **merged after** S02.
