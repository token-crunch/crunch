# GUARDRAILS.md — Deterministic Quality Gates

Every commit by an implementing agent passes through the gates below. They are
deterministic: same input, same verdict, no LLM in the loop. The LLM judge
(ACCEPTANCE.md) evaluates *design* conformance; these gates catch *mechanical* slop
before it ever reaches the judge.

Authoritative config files (contents, not descriptions — they live in this repo):

| File | Purpose |
|---|---|
| `.pre-commit-config.yaml` | wires every hook (this doc §2) |
| `ruff.toml` | lint + format policy (§3) |
| `.pyscn.toml` | structural-quality thresholds (§6) |
| `scripts/hooks/check_forbidden_patterns.py` | markers / print / bare except / sleep (§5.1) |
| `scripts/hooks/check_file_limits.py` | 500-line files, 60-line functions (§5.2) |
| `scripts/hooks/check_layout.py` | SPEC §4 layout enforcement (§5.3) |
| `scripts/hooks/check_secrets.py` | API-key regex gate (§5.4) |
| `scripts/hooks/check_suppressions.py` | justified-suppression policy (§4, §3) |
| `scripts/hooks/check_commit_msg.py` | conventional commits + task ID (§7) |
| `.github/workflows/ci.yml` | CI-only checks (§6) |

Setup (once, part of T01): `uv sync --all-groups && uv run pre-commit install
--hook-type pre-commit --hook-type commit-msg`.

Pinned tool versions (must match pyproject.toml / uv.lock everywhere they appear):
`ruff==0.15.20`, `basedpyright==1.39.9`, `pyscn==1.25.0`, `pre-commit~=4.2`,
`pytest~=8.4`, `pytest-cov~=6.2`. pyproject's dev group therefore is:
`pytest~=8.4, pytest-cov~=6.2, ruff==0.15.20, basedpyright==1.39.9, pyscn==1.25.0,
pre-commit~=4.2`.

## 1. What runs where (pre-commit vs. CI)

| Check | pre-commit | CI | Why the split |
|---|---|---|---|
| ruff check + format (gate mode, no autofix) | ✔ | ✔ | fast |
| basedpyright strict (`uv run basedpyright`) | ✔ | ✔ | fast enough (<15 s warm) |
| pyscn `--select deadcode,deps --max-cycles 0` | ✔ | ✔ | CFG dead code + circular imports are fast |
| pyscn full `check` incl. Type 1–2 clone detection | ✖ | ✔ | clone detection over the whole repo is too slow for every commit — documented split per the guardrails brief |
| pytest non-docker + coverage ≥ 80% | ✔ | ✔ | suite is designed to stay < 60 s |
| pytest `-m docker` (real containers) | ✖ | ✔ | needs the daemon, minutes not seconds |
| all custom hooks (§5) | ✔ | ✔ (via `pre-commit run --all-files`) | trivial cost |
| commit-msg convention (§7) | ✔ (commit-msg stage) | n/a | commit-time property |

## 2. Hook wiring

See `.pre-commit-config.yaml`. Policy notes:

- **No autofix at commit time.** `ruff-check` runs without `--fix` and `ruff-format`
  with `--check`: the agent gets a deterministic failure and must fix and restage,
  which keeps the feedback loop explicit instead of silently mutating its work.
- All local hooks run `uv run ...` so the versions come from `uv.lock`, never from
  whatever is on PATH. The ruff mirror rev (`v0.15.20`) MUST equal the pyproject pin;
  bumping one without the other is a review-rejectable change.
- `pytest-coverage` runs the full non-docker suite on every commit (not just changed
  tests). DECISION: "changed scope" test selection breaks coverage accounting and
  invites gaming by touching few files; the whole non-docker suite is the scope, and
  it is kept fast by pushing all container work behind the `docker` marker.

## 3. ruff (lint + format)

`ruff.toml` is authoritative. Summary of the policy it encodes:

- Line length **100**, target py312, double quotes, spaces.
- `F` (includes **F401 unused imports, F841 unused variables**), `E/W`, `I`, `N`, `UP`,
  `B`, `A`, `C4`, `SIM`, `ARG`, `PTH`, `RET`, `RUF` all on, with **zero** blanket
  ignores.
- **C901 McCabe complexity ≤ 10**, no exceptions.
- **Full `S` (flake8-bandit) security ruleset enabled.** The harness legitimately uses
  `subprocess` for docker/git — those call sites suppress the specific rule per line
  with a justification, e.g.:

```python
proc = subprocess.run(argv, capture_output=True, check=False)  # noqa: S603  # argv built from validated config; shell=False always
```

  `check_suppressions.py` rejects any `# noqa` that lacks a specific code or the
  trailing justification comment. Tests get exactly one file-level exemption: `S101`
  (pytest asserts) via per-file-ignores.
- Do **not** add standalone bandit or radon; ruff `S` and `C901` cover both concerns.

## 4. Type checking — basedpyright strict

- `basedpyright==1.39.9` (pyright fork, pure PyPI wheel, no Node runtime fetch),
  pinned in the dev group, run as a local pre-commit hook via `uv run basedpyright`.
  **mypy is not used anywhere** (supersedes the SPEC-brief default; see SPEC §3
  DECISION).
- `pyproject.toml` sets `[tool.basedpyright] typeCheckingMode = "strict"`, and
  `include = ["src", "tests", "scripts"]`.
- Suppression policy, enforced by `check_suppressions.py`:
  - `# type: ignore` is **banned outright**.
  - `# pyright: ignore` is only legal in the form
    `# pyright: ignore[ruleName]  # <justification>` — specific rule, trailing
    justification comment, both mandatory.

## 5. Custom deterministic hooks

Full sources live in `scripts/hooks/` (they are part of this deliverable). Behavior:

### 5.1 `check_forbidden_patterns.py`
- `TODO`/`FIXME`/`XXX` in any staged `.py/.sh/.yaml/.yml/.toml` file → fail. Deferred
  work goes in the issue tracker, not the source.
- `print(` in `src/crunch/*.py` **except `src/crunch/cli.py`** → fail (SPEC §18.4:
  only the CLI talks to the terminal).
- Bare `except:` in any Python file → fail.
- `time.sleep(` in library code (`src/crunch/` except `cli.py`) → fail; sleeps are
  injected as callables from the CLI (see T16).

### 5.2 `check_file_limits.py`
- Any staged text file > **500 lines** → fail (excluded: `uv.lock`, `*.md`,
  `tests/fixtures/**` — wired via the hook's `exclude` in `.pre-commit-config.yaml`).
- Any Python function/method > **60 lines** (def through end, decorators excluded,
  measured via `ast`) → fail.

### 5.3 `check_layout.py`
- Every staged path must match the allowlist derived from SPEC §4. Anything else →
  fail. Extending the layout requires editing SPEC §4 *and* the allowlist in the same
  commit.

### 5.4 `check_secrets.py`
- Fails on Anthropic (`sk-ant-…`), OpenAI-style (`sk-…{20,}`), AWS (`AKIA…`), GitHub
  (`ghp_…`), and bearer-token patterns in any staged file.
- The pattern set is intentionally identical to `crunch.redact.STATIC_PATTERNS` (T09);
  the two must be changed together.
- **Convention:** tests needing a fake key must build it at runtime
  (`"sk-ant-" + "x" * 24`), never as a literal, so this gate stays absolute.

## 6. pyscn structural gate

`.pyscn.toml` is authoritative; thresholds live there, not here. What it enforces:

- **Clone detection**: fail on Type 1–2 clones — near-verbatim duplicates at
  `similarity_threshold = 0.95`, `min_lines = 8`, `min_nodes = 20`.
- **CFG dead-code detection**: unreachable code at `min_severity = "warning"` fails.
- **Circular imports**: `--max-cycles 0` on the check command — the dependency graph
  must stay acyclic.
- **Complexity backstop**: pyscn thresholds 9/10, behind ruff's hard C901 ≤ 10.

Split (per §1): pre-commit runs `pyscn check --select deadcode,deps --max-cycles 0
src` (fast); the full `pyscn check src` including whole-repo clone detection runs in
CI only, because clone detection over the repository is too slow for a per-commit
hook.

## 7. Commit message convention

`check_commit_msg.py` (commit-msg stage) requires the first line to match:

```
<type>(Tnn): <subject ≤ 72 chars>
```

with `<type> ∈ {feat, fix, docs, test, refactor, perf, chore, build, ci}` and `Tnn` a
TASKS.md task ID — e.g. `feat(T07): materialize workspaces from git and tarball refs`.
Git-generated `Merge …` / `Revert "…"` messages are exempt. This makes every commit
attributable to a backlog task, which the acceptance judge and reviewers rely on.

## 8. Test + coverage gate

- `uv run pytest -m "not docker" -q --cov=src/crunch --cov-fail-under=80` runs on
  every commit. **Threshold: 80%** — pragmatic for a harness whose riskiest code
  (container orchestration) is exercised behind fakes at unit level and behind the
  `docker` marker in CI; below 80% means required tests from TASKS.md are missing.
- A commit with failing tests, or with source changes and no tests, cannot land: the
  coverage gate fails when new uncovered code dilutes the percentage.
- Docker-marked tests are the only tests allowed to require the daemon; they run in CI
  (`.github/workflows/ci.yml`) and before releases, not per commit.
