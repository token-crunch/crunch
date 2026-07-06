# SPEC.md — `crunch`: Agentic-Coding Benchmark Harness

Version: 1.0.0-draft (this document is the single source of truth; TASKS.md, ACCEPTANCE.md
and GUARDRAILS.md reference its section numbers — do not renumber sections without
updating those files).

---

## 1. Overview and Goals

`crunch` is a single-machine benchmark harness for measuring CLI coding agents on
real-repository tasks. It powers recurring publication content:

- Cross-model comparisons (Claude Code, Codex CLI, open-weight models via
  OpenAI-compatible APIs) on identical tasks under one unified scaffold.
- A/B tests of context strategies (`none` / `AGENTS.md` / skills directory / OKF bundle).
- Skill/loop-pattern efficacy measurements against a no-skill baseline.

It reports pass rate, token usage, API cost (USD), cost-per-resolved-task, and variance
across repeated runs. Task content is organized into *waves* that are private while
active and exported for public disclosure after retirement. The harness code itself is
always public.

Operating constraints (binding on all design decisions):

- One Linux machine (laptop or one VPS) with Docker Engine. No Kubernetes, no
  cloud-managed services, no distributed execution.
- Solo/small-team operation: boring, cheap, low-ops technology only.
- Runs execute **sequentially** (one container set at a time). Parallelism is a non-goal
  (§20).

---

## 2. Architecture

### 2.1 Components

| Component | Module(s) | Responsibility |
|---|---|---|
| Task format | `taskspec.py` | Load/validate a task directory: manifest, base repo ref, prompt, hidden verifier, environment definition, context artifacts. Enforces verifier secrecy rules (§5.3). |
| Runner | `runner.py`, `dockerio.py`, `workspace.py` | Execute one (task × agent-config × model × strategy × run_index) combination in an isolated Docker container with enforced limits. |
| Context-strategy injection | `contextinject.py` | Copy the selected context artifacts into the workspace before agent start. First-class matrix dimension (§7). |
| Agent adapters | `agents/` | Wrap CLI coding agents: install script, invocation command, transcript parsing, env passthrough, allowed API endpoints. |
| Egress control | `proxy.py`, `images/proxy/` | Per-run internal Docker network + tinyproxy sidecar with a domain allowlist; only model API endpoints are reachable (§8.3). |
| Verifier | `verifier.py` | Run hidden tests in a **fresh** container against the agent's final workspace state; deterministic exit 0/1 plus optional partial-credit score (§9). |
| Trajectory capture | `trajectory.py`, `redact.py` | Normalized transcript (every prompt, tool call, output), token counts, cost, wall time, final git diff; documented on-disk layout (§10). |
| Pricing | `pricing.py` | Model→USD pricing table; computes cost when the agent does not self-report (§11). |
| Results store | `store.py` | SQLite, append-only runs keyed by (task_id, wave_id, agent, model, context_strategy, run_index, attempt, harness_version) (§12). |
| Run matrix | `matrix.py` | Expand a matrix config into cells × N repeats, run sequentially, resume support (§13). |
| Wave lifecycle | `wave.py`, `export.py` | create → freeze (content hash manifest) → retire → export for disclosure, including per-run trajectories (§14). |
| Report generator | `report/tables.py`, `report/charts.py` | Publication-ready Markdown tables + PNG/SVG charts, filterable by wave/agent/model/strategy (§15). |
| CLI | `cli.py` | Typer entry point exposing everything above (§16). |

All required components from the product brief are present; none dropped. One addition:
the **egress proxy** is split out as its own component because network restriction is a
cross-cutting security requirement, not a runner implementation detail.

### 2.2 Data flow

```mermaid
flowchart TB
    subgraph inputs [Inputs]
        WAVE[Wave dir: tasks + manifests + prompts + verifiers + context artifacts]
        ACFG[Agent configs YAML]
        MTX[Matrix config YAML]
        GCFG[crunch.toml global config]
        PRICE[pricing.yaml]
    end

    MTX --> MATRIX[matrix.py: expand cells]
    WAVE --> TASKSPEC[taskspec.py: load and validate]
    ACFG --> ADAPTER[agents/: adapter]
    GCFG --> RUNNER

    MATRIX --> RUNNER[runner.py: execute_run]
    TASKSPEC --> RUNNER
    ADAPTER --> RUNNER

    RUNNER --> WS[workspace.py: clone repo at pinned commit into run dir]
    WS --> CTX[contextinject.py: copy strategy artifacts]
    CTX --> PROXY[proxy.py: internal network + tinyproxy allowlist]
    PROXY --> AGENTC[Agent container: task image + agent CLI layer]
    AGENTC --> TRAJ[trajectory.py: normalized transcript, tokens, redaction]
    AGENTC --> DIFF[workspace.py: final git diff + workspace tarball]
    DIFF --> VER[verifier.py: fresh container, hidden tests, network none]
    PRICE --> COST[pricing.py: cost USD]
    TRAJ --> COST

    VER --> STORE[(store.py: SQLite results.db)]
    COST --> STORE
    TRAJ --> RUNDIR[(runs/ on-disk artifacts)]
    DIFF --> RUNDIR
    VER --> RUNDIR

    STORE --> REPORT[report/: Markdown tables + PNG/SVG charts]
    STORE --> EXPORT[export.py: retired wave disclosure bundle]
    RUNDIR --> EXPORT
    WAVE --> EXPORT
```

### 2.3 Run lifecycle (state machine)

```
PENDING → MATERIALIZED → AGENT_RUNNING → AGENT_DONE → VERIFYING → RECORDED
                    \→ INFRA_ERROR (any infra fault) → retried (new attempt) or recorded invalid
```

A run is *recorded* exactly once per attempt. Attempts are append-only rows (§12, §18).

---

## 3. Technology Decisions (Pinned)

| Concern | Decision | Version pin |
|---|---|---|
| Language | Python | 3.12 (`.python-version` = `3.12`; `requires-python = ">=3.12,<3.13"`) |
| Dependency mgmt | `uv` with `uv.lock` committed | uv >= 0.7 (lockfile is authoritative) |
| CLI | `typer` | `typer~=0.16` |
| Docker | **subprocess wrapper around the `docker` CLI** | Docker Engine >= 27 |
| YAML | `PyYAML` (`yaml.safe_load` only) | `PyYAML~=6.0` |
| TOML | stdlib `tomllib` (read-only; we never write TOML) | stdlib |
| DB | stdlib `sqlite3` | stdlib |
| Tests | `pytest` + `pytest-cov` | `pytest~=8.4`, `pytest-cov~=6.2` |
| Lint/format | `ruff` (lint + format, replaces black/isort/flake8/bandit/radon) | `ruff==0.15.20` |
| Types | `basedpyright` strict | `basedpyright==1.39.9` |
| Structural quality | `pyscn` | `pyscn==1.25.0` |
| Charts | `matplotlib` (Agg backend, no GUI) | `matplotlib~=3.10` |
| Hooks | `pre-commit` | `pre-commit~=4.2` |
| Egress proxy | tinyproxy in `alpine:3.20`-based image built by us | tinyproxy from alpine 3.20 repo |

Deviations from the brief, each justified in one sentence:

- **DECISION:** `basedpyright==1.39.9` strict replaces `mypy --strict` — the brief's
  Deliverable 4 explicitly mandates basedpyright and forbids mypy, so the Deliverable 1
  pin is superseded; basedpyright is a pure PyPI wheel with no Node fetch and strict mode
  is a superset of what we need.
- **DECISION:** Docker via `subprocess` (not `docker` SDK) — one fewer dependency, the
  CLI is the most stable and debuggable interface, and we need `docker build`/network
  commands that are awkward in the SDK.
- **DECISION:** `typer` chosen over `argparse` — subcommand-heavy CLI with typed options
  is materially less code in typer.

---

## 4. Repository Layout

Every file created by any implementation task MUST live inside this tree (enforced by a
pre-commit hook, see GUARDRAILS.md). One line of purpose per entry.

```
token-crunch/                        # public harness repo root
├── SPEC.md                          # this document
├── TASKS.md                         # implementation backlog
├── ACCEPTANCE.md                    # LLM-judge rubrics
├── GUARDRAILS.md                    # quality-gate documentation
├── IMPROVEMENTS.md                  # post-v1 improvement suggestions (source of specs/)
├── README.md                        # user-facing quickstart
├── specs/                           # self-contained post-v1 improvement specs (S01..S10)
│   ├── README.md                    # spec index, conflict matrix, merge order
│   └── S*.md                        # one spec per improvement
├── pyproject.toml                   # project metadata, deps, tool config (pytest, basedpyright)
├── uv.lock                          # pinned dependency lockfile (committed)
├── .python-version                  # "3.12" for uv
├── ruff.toml                        # ruff lint+format config
├── .pyscn.toml                      # pyscn structural-quality config
├── .pre-commit-config.yaml          # hook wiring
├── .gitignore                       # ignores runs/, results.db, reports/, .venv/
├── crunch.toml.example              # annotated global config template (§17.4)
├── src/
│   └── crunch/
│       ├── __init__.py              # __version__ = harness version string
│       ├── cli.py                   # typer app; ONLY module allowed to print()
│       ├── config.py                # crunch.toml loading → HarnessConfig
│       ├── models.py                # shared enums + frozen dataclasses (RunKey, RunLimits, ...)
│       ├── errors.py                # exception hierarchy (CrunchError and subclasses)
│       ├── taskspec.py              # task manifest load + validation
│       ├── wave.py                  # wave create/freeze/retire, freeze hashing
│       ├── export.py                # retired-wave disclosure export
│       ├── workspace.py             # git clone cache, checkout, diff, archive
│       ├── contextinject.py         # context-strategy artifact injection
│       ├── dockerio.py              # subprocess wrapper for docker CLI
│       ├── proxy.py                 # egress proxy sidecar lifecycle
│       ├── runner.py                # execute_run orchestration + retries
│       ├── verifier.py              # hidden-test execution in fresh container
│       ├── trajectory.py            # transcript normalization, metrics
│       ├── redact.py                # secret redaction for all captured text
│       ├── pricing.py               # pricing table + cost computation
│       ├── store.py                 # SQLite results store
│       ├── matrix.py                # matrix config expansion + sequential executor
│       ├── report/
│       │   ├── __init__.py          # empty
│       │   ├── tables.py            # aggregation + Markdown rendering
│       │   └── charts.py            # matplotlib PNG/SVG chart rendering
│       └── agents/
│           ├── __init__.py          # empty
│           ├── base.py              # AgentConfig, AgentAdapter ABC
│           ├── registry.py          # kind → adapter class lookup
│           ├── echo.py              # trivial deterministic agent (walking skeleton + tests)
│           ├── claude_code.py       # Claude Code adapter
│           ├── codex_cli.py         # Codex CLI adapter
│           └── opencode.py          # OpenAI-compatible-API agent (opencode) adapter
├── images/
│   ├── proxy/Dockerfile             # alpine:3.20 + tinyproxy (egress allowlist sidecar)
│   └── README.md                    # image build notes
├── configs/
│   ├── agents/
│   │   ├── echo.yaml                # echo agent config
│   │   ├── claude-code.yaml         # Claude Code agent config
│   │   ├── codex-cli.yaml           # Codex CLI agent config
│   │   └── opencode.yaml            # opencode agent config
│   ├── pricing.yaml                 # model → USD-per-Mtok pricing table
│   └── matrix.example.yaml          # annotated matrix config (§17.3)
├── examples/
│   └── waves/
│       └── wave-000-example/        # public example wave (never used for real results)
│           ├── wave.yaml            # wave metadata
│           └── tasks/
│               └── echo-roundtrip/  # trivial task solvable by the echo agent
│                   ├── task.yaml    # manifest (§17.2)
│                   ├── prompt.md    # agent-visible prompt
│                   ├── repo.tar.gz  # tiny base repo as tarball (no network needed)
│                   ├── environment/Dockerfile  # minimal python:3.12-slim env
│                   ├── verifier/verify.sh      # hidden test
│                   └── context/AGENTS.md       # example context artifact
├── scripts/
│   └── hooks/                       # deterministic pre-commit hook scripts (see GUARDRAILS.md)
│       ├── check_forbidden_patterns.py  # TODO/FIXME/print/bare-except/sleep gate
│       ├── check_file_limits.py         # >500-line files, >60-line functions
│       ├── check_layout.py              # files outside this layout
│       ├── check_secrets.py             # API-key regex gate
│       ├── check_suppressions.py        # unjustified ignore/noqa gate
│       └── check_commit_msg.py          # conventional commit + task-ID gate
└── tests/
    ├── conftest.py                  # shared fixtures (tmp task dirs, fake docker, in-mem db)
    ├── fixtures/                    # static test data (sample manifests, transcripts)
    └── test_*.py                    # one test module per src module (mirrors src names)
```

**Private data (NOT in this repo).** Live wave content and run artifacts are secret while
a wave is active, so they live outside the public repo, at paths set in `crunch.toml`:

```
~/crunch-data/                       # DECISION: private data root, separate from harness repo
├── waves/<wave-id>/...              # same per-task layout as examples/waves/
├── runs/...                         # per-run artifacts (§10.2)
├── exports/...                      # disclosure bundles
└── results.db                       # SQLite results store
```

---

## 5. Task Format

### 5.1 Task directory layout

A *task* is a directory under `<waves_dir>/<wave-id>/tasks/<task-id>/`:

```
<task-id>/
├── task.yaml            # manifest — REQUIRED (§17.2)
├── prompt.md            # natural-language prompt shown to the agent — REQUIRED
├── environment/
│   └── Dockerfile       # task environment; OR manifest may pin `environment.image` instead
├── repo.tar.gz          # base repo tarball (alternative to git reference)
├── verifier/            # HIDDEN from agent — REQUIRED
│   ├── verify.sh        # entrypoint, exit 0 = pass, exit 1 = fail — REQUIRED
│   └── ...              # any support files (tests, fixtures, goldens)
└── context/             # OPTIONAL context artifacts for strategy injection (§7)
    ├── AGENTS.md        # for strategy agents_md
    ├── skills/          # for strategy skills
    └── okf/             # for strategy okf (Open Knowledge Format bundle)
```

Task IDs and wave IDs match `^[a-z0-9][a-z0-9-]{1,63}$`.

### 5.2 Manifest

See §17.2 for the complete annotated example. Structural rules:

- `repo` must specify exactly one of: (`git_url` + `commit` — full 40-char SHA required),
  or (`tarball` + `tarball_sha256`).
- `environment` must specify exactly one of: `dockerfile` (path relative to task dir) or
  `image` (a digest-pinned reference, e.g. `python:3.12-slim@sha256:...`).
- `limits` (wall clock, max turns, budget USD) are required per task; matrix configs may
  only *lower* them, never raise (§13).
- Every path in the manifest must resolve inside the task directory (no `..`, no
  absolute paths, no symlinks escaping the task dir).

### 5.3 Verifier secrecy rules (normative)

1. The `verifier/` directory is NEVER copied into, mounted into, or otherwise readable
   from the agent's workspace or the agent's container.
2. The agent container never receives the task directory itself — only the materialized
   workspace (base repo + injected context artifacts) and the prompt file mounted at
   `/crunch/prompt.md` (outside `/workspace`, so it never appears in the diff).
3. `taskspec.validate_task_dir` MUST fail a task whose base repo tarball or context
   artifacts contain a file or directory named `verifier` at the top level (defense
   against accidental leaks in authoring).
4. The verifier runs in a separate, fresh container after the agent container has been
   removed (§9); the verifier is mounted read-only.

---

## 6. Agent Adapters and Configs

### 6.1 Agent config file

One YAML file per agent under `configs/agents/` (§17.1 for the annotated example).
Loaded into the frozen dataclass:

```python
@dataclass(frozen=True, slots=True)
class AgentConfig:
    name: str                      # unique id used in run identity, e.g. "claude-code"
    kind: str                      # adapter key in agents/registry.py, e.g. "claude_code"
    models: tuple[str, ...]        # models this agent may run (matrix validation)
    env_passthrough: tuple[str, ...]  # host env var names forwarded into the agent container
    api_endpoints: tuple[str, ...]    # domains allowed through the egress proxy
    extra: Mapping[str, str]       # adapter-specific settings (flag overrides etc.)
```

### 6.2 Adapter contract

```python
class AgentAdapter(abc.ABC):
    kind: ClassVar[str]

    def __init__(self, config: AgentConfig) -> None: ...

    @abc.abstractmethod
    def install_script(self) -> str:
        """Bash script that installs the agent CLI inside the task image (§6.3)."""

    @abc.abstractmethod
    def build_command(self, prompt_path: str, model: str, limits: RunLimits) -> list[str]:
        """Full argv to run the agent non-interactively against /workspace."""

    @abc.abstractmethod
    def parse_transcript(self, stdout_path: Path) -> Trajectory:
        """Parse the agent's raw output into a normalized Trajectory (§10.1)."""

    def context_targets(self, strategy: ContextStrategy) -> tuple[str, ...]:
        """Workspace-relative destination paths for a context artifact (§7)."""

    def env(self, model: str) -> dict[str, str]:
        """Resolved env for the agent container: passthrough vars + proxy vars added by runner."""
```

Adapters are registered in `agents/registry.py` by `kind`. Unknown kinds raise
`UnknownAgentKindError` (exit code 2 at the CLI).

### 6.3 Combined image build

**DECISION:** The agent CLI must run inside the *task's* environment (it needs the task's
toolchain to build/test), so the runner builds a **combined image** per (task, agent)
pair rather than shipping agent binaries via volume mounts (Node/npm-based CLIs don't
relocate cleanly):

```
FROM <task-image>
COPY install-agent.sh /opt/crunch/install-agent.sh
RUN bash /opt/crunch/install-agent.sh && rm /opt/crunch/install-agent.sh
```

Tag: `crunch-run:<task_image_id[:12]>-<agent_name>-<sha256(install_script)[:12]}>`.
Rebuilt only when missing (`dockerio.image_exists`). Install scripts pin agent CLI
versions (e.g. `npm install -g @anthropic-ai/claude-code@<pinned>`).

### 6.4 Built-in adapters (v1)

| name | kind | CLI | invocation sketch |
|---|---|---|---|
| `echo` | `echo` | none (pure bash) | copies `/crunch/prompt.md` body into `/workspace/ECHO.txt`, emits one fake result JSON line; exists for the walking skeleton and tests |
| `claude-code` | `claude_code` | Claude Code (npm, pinned) | `claude -p "$(cat /crunch/prompt.md)" --output-format stream-json --max-turns N --model M --dangerously-skip-permissions` |
| `codex-cli` | `codex_cli` | Codex CLI (npm, pinned) | `codex exec --model M --json --skip-git-repo-check --sandbox danger-full-access "$(cat /crunch/prompt.md)"` |
| `opencode` | `opencode` | opencode (pinned) | `opencode run --model openrouter/M --print-logs "$(cat /crunch/prompt.md)"`; serves any OpenAI-compatible provider (OpenRouter/Fireworks) for open-weight models |

Permission bypass flags are safe because the container is the sandbox (§19). Exact
flags are pinned in each adapter's `extra` defaults and may be overridden per agent
config; adapters must fail with `AgentInvocationError` if the CLI version found at
runtime does not match the pinned version.

---

## 7. Context-Strategy Injection

`ContextStrategy` is a first-class run-identity dimension:

```python
class ContextStrategy(enum.StrEnum):
    NONE = "none"          # no artifacts injected
    AGENTS_MD = "agents_md"  # task's context/AGENTS.md → workspace
    SKILLS = "skills"        # task's context/skills/ → agent-specific skills dir
    OKF = "okf"              # task's context/okf/ → workspace/okf/ + pointer in AGENTS.md position
```

**DECISION:** Context artifacts live *inside the task directory* (`context/`), because
AGENTS.md/skills content is inherently repo/task-specific; shared boilerplate is the task
author's copy-paste concern, not the harness's.

Injection happens in `contextinject.inject_context(task, strategy, workspace, adapter)`
AFTER repo materialization and BEFORE agent start. Destination paths come from
`adapter.context_targets(strategy)` because agents read context from different locations:

| strategy | default targets | claude_code targets | codex_cli targets |
|---|---|---|---|
| `none` | () | () | () |
| `agents_md` | `("AGENTS.md",)` | `("AGENTS.md", "CLAUDE.md")` (same content, two copies) | `("AGENTS.md",)` |
| `skills` | `(".agents/skills/",)` | `(".claude/skills/",)` | `(".agents/skills/",)` |
| `okf` | `("okf/", "AGENTS.md")` — the AGENTS.md is auto-generated with a single line pointing at `okf/` | same + `CLAUDE.md` copy | same as default |

Rules:

- Requesting a strategy whose artifact is missing from the task is a
  `TaskValidationError` at matrix-expansion time (never silently degraded to `none`).
- Injected files are committed to the workspace git index *before* the agent starts
  (`git add -A && git commit -m "crunch: inject context"`), so they never pollute the
  final diff.

---

## 8. Runner

### 8.1 Workspace materialization

`workspace.materialize_workspace(task, dest, git_cache_dir)`:

1. **git ref:** `git clone --no-checkout <cache>/repo-<sha256(git_url)[:16]> dest`
   (cache populated/updated with `git fetch` from a mirror clone; network only touches
   the *host*, never the agent container), then `git checkout <commit>`.
2. **tarball ref:** verify `sha256(tarball) == tarball_sha256`, extract into `dest`,
   `git init && git add -A && git commit -m "crunch: base"` so diffing works uniformly.
3. Result: `dest` is a git repo at a deterministic commit with a clean status.

`workspace.compute_diff(workspace)` returns `git add -AN && git diff HEAD` output
(host-side git). `workspace.archive_workspace(workspace, dest_tar_gz)` snapshots the
final state. **DECISION:** the final workspace tarball is kept by default
(`keep_workspace_tarball = true` in `crunch.toml`) so verifiers can be re-run and waves
audited; it is the largest artifact, so the flag exists for disk-constrained setups.

### 8.2 Agent execution

Per attempt, `runner.execute_run`:

1. Create run dir (§10.2), materialize workspace into `<run_dir>/workspace/`.
2. Inject context artifacts (§7); commit them.
3. Ensure task image (build from Dockerfile or pull pinned image) and combined image (§6.3).
4. Start egress proxy + internal network (§8.3).
5. `docker run` the combined image:
   - `--network <run-internal-net>`, `--name crunch-agent-<run_id>`
   - mounts: `<run_dir>/workspace` → `/workspace` (rw), `<run_dir>/prompt.md` →
     `/crunch/prompt.md` (ro)
   - workdir `/workspace`
   - env: adapter passthrough vars + `HTTP_PROXY`/`HTTPS_PROXY`/`NO_PROXY` from proxy
   - `--memory 8g --cpus 4 --pids-limit 4096` (configurable in `crunch.toml`)
   - argv from `adapter.build_command("/crunch/prompt.md", model, limits)`
   - stdout/stderr streamed to `<run_dir>/raw/agent-stdout.log` / `agent-stderr.log`
6. Enforce limits (§8.4).
7. On agent exit: parse trajectory, redact secrets, compute diff, archive workspace,
   tear down container/proxy/network (always, in `finally`).
8. Run verifier (§9), compute cost (§11), write `meta.json`/`metrics.json`, insert the
   run row (§12).

### 8.3 Network egress restriction

**DECISION:** Allowlisting is done with an HTTP(S) proxy sidecar rather than host
iptables — it needs no root on the host beyond Docker itself and is fully per-run.

- Per run: `docker network create --internal crunch-net-<run_id>` (no route to the
  outside world).
- A `crunch-proxy` container (tinyproxy on alpine:3.20, image built once from
  `images/proxy/Dockerfile`) is attached to BOTH `crunch-net-<run_id>` and the default
  bridge. Its generated config sets `FilterDefaultDeny Yes` with a filter file listing
  exactly the domains from the agent config's `api_endpoints` (anchored regexes, e.g.
  `^api\.anthropic\.com$`).
- The agent container sits only on the internal network and gets
  `HTTP_PROXY=http://<proxy-ip>:8888`, `HTTPS_PROXY=...`, `NO_PROXY=""`. HTTPS flows via
  CONNECT; DNS resolution happens on the proxy side, so the agent container needs no
  external DNS. Direct egress is impossible (internal network), so an agent CLI that
  ignored proxy vars would simply fail to connect — fail-closed.
- The verifier container runs with `--network none` (§9).

### 8.4 Limits enforcement (all three mandatory, per-run configurable)

| Limit | Source | Enforcement | Outcome when hit |
|---|---|---|---|
| Wall clock | `task.limits.wall_clock_seconds` (matrix may lower) | `subprocess` timeout on the `docker run`; on expiry `docker kill` | status `failed`, detail `timeout` (agent failure — the task was not solved in budget) |
| Max turns | `task.limits.max_turns` | passed natively to the CLI where supported (`--max-turns` for Claude Code); otherwise the runner counts `assistant_message` events in the streamed transcript and kills at the limit | status `failed`, detail `turn_limit` |
| Budget USD | `task.limits.budget_usd` | **DECISION:** where the CLI streams cumulative cost/usage events (Claude Code, Codex CLI), the runner watches the stream and kills on breach; where it does not (opencode), cost is computed post-hoc from the pricing table and the run is marked over-budget after the fact — both count as `budget_exceeded` | status `failed`, detail `budget_exceeded` |

Timeout/turn/budget terminations are **agent failures**, not infra failures: the
workspace state at kill time is still verified (an agent may have solved the task before
overrunning chatter), but the failure detail is recorded regardless of verdict only when
the verifier also fails; a verifier pass wins (status `passed`, detail null).

---

## 9. Verifier

`verifier.run_verifier(task, workspace, docker, out_dir, *, recheck_on_fail=True)`:

1. Copy the agent's final workspace to a scratch dir (verifier must not mutate the
   preserved artifact).
2. `docker run` a **fresh container from the task image** (never the combined agent
   image, never the agent's container):
   - `--network none`
   - mounts: scratch workspace → `/workspace` (rw), task `verifier/` → `/verifier` (ro),
     `<out_dir>/out` → `/verifier-out` (rw)
   - command: `bash /verifier/verify.sh`, timeout `task.verifier_timeout_seconds`
3. Verdict: exit code 0 → pass; exit code 1 → fail; any other exit code or timeout →
   verifier infra error (`VerifierError`, run becomes `infra_error`, retried per §18).
4. Partial credit: if `task.partial_credit` is true, `verify.sh` must write a single
   float in `[0.0, 1.0]` to `/verifier-out/score.txt`; missing/invalid file with
   `partial_credit: true` is a `VerifierError`. When false, score is `1.0`/`0.0` from
   the exit code.
5. Flake detection: on a fail verdict (and `recheck_on_fail`), the verifier re-runs once
   in another fresh container from the same preserved workspace. Disagreement between
   the two verdicts ⇒ `VerifierResult.flaky = True`; the runner records the run as
   `needs_review` and flags the task in the store (§12, §18.3).

Verifiers MUST test observable behavior (run the code, hit its CLI/API, check outputs),
not implementation details; this is a task-authoring rule enforced editorially and via
the wave-freeze review checklist, not by code.

---

## 10. Trajectory Capture

### 10.1 Normalized transcript

`transcript.jsonl` — one JSON object per line, schema (stable, versioned via
`meta.json.transcript_schema = 1`):

```json
{"seq": 3, "kind": "tool_call", "content": "grep -r 'evict' src/", "tool_name": "bash", "raw": { }}
```

- `seq` (int, 1-based, dense), `kind` ∈ `system | user_message | assistant_message |
  tool_call | tool_result | result`, `content` (string, redacted §19), `tool_name`
  (string or null), `raw` (the original agent-native event, redacted).
- `Trajectory` also carries `usage: TokenUsage` (`input_tokens`, `output_tokens`,
  `cache_read_tokens`, `cache_write_tokens`; unknown values are `0` with
  `meta.json.usage_complete = false`), `reported_cost_usd: float | None`, and
  `turns: int` (count of `assistant_message` events).

### 10.2 On-disk run layout (documented, stable)

```
<runs_dir>/<wave_id>/<task_id>/<agent>__<model_slug>__<strategy>/r<run_index>a<attempt>/
├── meta.json            # RunKey fields, attempt, status, failure_detail, timestamps,
│                        #   harness_version, image ids, transcript_schema, usage_complete
├── prompt.md            # exact prompt file given to the agent
├── transcript.jsonl     # normalized transcript (§10.1)
├── metrics.json         # tokens, cost_usd, cost_source ("agent"|"pricing_table"),
│                        #   wall_seconds, turns, score
├── workspace.diff       # final git diff (unified, includes untracked via add -N)
├── workspace.tar.gz     # final workspace snapshot (if keep_workspace_tarball)
├── raw/
│   ├── agent-stdout.log # agent CLI stdout, verbatim but secret-redacted
│   └── agent-stderr.log # agent CLI stderr, verbatim but secret-redacted
└── verifier/
    ├── r1/{stdout.log,stderr.log,result.json}   # first verifier pass
    └── r2/{...}                                 # flake re-check, when performed
```

`model_slug` = model with `/` and `:` replaced by `-` (e.g.
`deepseek/deepseek-v3.2` → `deepseek-deepseek-v3.2`).

---

## 11. Pricing and Cost

`configs/pricing.yaml` maps model id → USD per 1M tokens:

```yaml
schema_version: 1
models:
  claude-sonnet-4-6:
    input_per_mtok: 3.00
    output_per_mtok: 15.00
    cache_read_per_mtok: 0.30
    cache_write_per_mtok: 3.75
  "deepseek/deepseek-v3.2":
    input_per_mtok: 0.25
    output_per_mtok: 0.85
    cache_read_per_mtok: 0.025
    cache_write_per_mtok: 0.25
```

Cost resolution order: (1) agent-reported cost (`cost_source = "agent"`), else
(2) computed from `TokenUsage` × pricing table (`cost_source = "pricing_table"`). A model
missing from the pricing table when needed is a config error (exit 2) at matrix start,
not at run end. Prices are frozen per wave at freeze time (a copy of `pricing.yaml` is
included in the wave freeze hash and export) so published cost numbers stay auditable.

---

## 12. Results Store (SQLite)

Single file `results.db` at `crunch.toml → paths.db_path`. Opened with
`PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON`. Schema version tracked in
`PRAGMA user_version` (v1 = 1). Full DDL (authoritative):

```sql
CREATE TABLE waves (
    wave_id     TEXT PRIMARY KEY,
    status      TEXT NOT NULL CHECK (status IN ('draft','frozen','retired','disclosed')),
    created_at  TEXT NOT NULL,          -- ISO-8601 UTC
    frozen_at   TEXT,
    retired_at  TEXT,
    disclosed_at TEXT,
    freeze_hash TEXT                    -- sha256 hex of the wave content manifest (§14.2)
);

CREATE TABLE tasks (
    wave_id       TEXT NOT NULL REFERENCES waves(wave_id),
    task_id       TEXT NOT NULL,
    manifest_hash TEXT NOT NULL,        -- sha256 of task.yaml at freeze time
    flagged       INTEGER NOT NULL DEFAULT 0,   -- 1 = excluded from reports pending review
    flag_reason   TEXT,
    PRIMARY KEY (wave_id, task_id)
);

CREATE TABLE runs (
    run_id           TEXT PRIMARY KEY,  -- uuid4 hex
    wave_id          TEXT NOT NULL,
    task_id          TEXT NOT NULL,
    agent            TEXT NOT NULL,     -- AgentConfig.name
    model            TEXT NOT NULL,
    context_strategy TEXT NOT NULL CHECK (context_strategy IN ('none','agents_md','skills','okf')),
    run_index        INTEGER NOT NULL,  -- 0-based repeat index within the cell
    attempt          INTEGER NOT NULL DEFAULT 1,  -- bumped on infra retry
    harness_version  TEXT NOT NULL,
    status           TEXT NOT NULL CHECK (status IN ('passed','failed','infra_error','needs_review')),
    failure_detail   TEXT CHECK (failure_detail IN ('verifier_failed','timeout','turn_limit',
                       'budget_exceeded','agent_crash','container_error','api_error',
                       'verifier_error','verifier_flake') OR failure_detail IS NULL),
    score            REAL CHECK (score IS NULL OR (score >= 0.0 AND score <= 1.0)),
    input_tokens     INTEGER,
    output_tokens    INTEGER,
    cache_read_tokens  INTEGER,
    cache_write_tokens INTEGER,
    cost_usd         REAL,
    cost_source      TEXT CHECK (cost_source IN ('agent','pricing_table') OR cost_source IS NULL),
    wall_seconds     REAL,
    turns            INTEGER,
    run_dir          TEXT NOT NULL,     -- relative to runs_dir
    started_at       TEXT NOT NULL,
    finished_at      TEXT,
    FOREIGN KEY (wave_id, task_id) REFERENCES tasks(wave_id, task_id),
    UNIQUE (wave_id, task_id, agent, model, context_strategy, run_index, attempt, harness_version)
);

CREATE INDEX idx_runs_cell ON runs (wave_id, agent, model, context_strategy);
```

Rules:

- **Append-only:** the only permitted mutations are `INSERT` into `runs`, wave status
  transitions in `waves`, and `tasks.flagged/flag_reason` updates. `ResultsStore` exposes
  no generic UPDATE/DELETE; there is no API to modify a recorded run.
- Repeats: `run_index ∈ [0, runs_per_cell)` supports N repeated runs per cell for
  variance reporting.
- Retries: an infra-failed attempt stays in the table (`status='infra_error'`) and the
  retry inserts `attempt+1`. Reports consider only the highest attempt per
  (cell, run_index) and exclude `infra_error`/`needs_review` rows and flagged tasks.

---

## 13. Run Matrix

`configs/matrix.example.yaml` (annotated in §17.3) defines: wave, task selector, list of
(agent, model) pairs, strategies, `runs_per_cell`. `matrix.py`:

- Expands to cells = tasks × (agent, model) × strategies; each cell × `runs_per_cell`
  run indices. Deterministic order: task_id, agent, model, strategy, run_index
  (lexicographic) — reproducible resume.
- Validates before running anything: wave is `frozen`; all models appear in their
  agent's `models` and in the pricing table; requested strategies exist for every
  selected task; matrix limit overrides only lower task limits.
- `--resume` skips (cell, run_index) combinations that already have a non-`infra_error`
  row at the current `harness_version`.
- Sequential execution only; failures of one run never abort the matrix (except
  KeyboardInterrupt and exhausted-infra-retry runs, which are recorded and skipped).

---

## 14. Wave Lifecycle

### 14.1 States

`draft → frozen → retired → disclosed` (one-way; enforced by `store.set_wave_status`).
Runs may only be recorded against `frozen` waves. Reports may cover frozen/retired/
disclosed waves. Export requires `retired` or `disclosed`.

### 14.2 Freeze hash

`wave.freeze_wave(wave_dir, store)`:

1. Walk every file under the wave dir (tasks, prompts, verifiers, context, Dockerfiles,
   tarballs) plus a snapshot copy of `configs/pricing.yaml` taken into
   `<wave_dir>/pricing.snapshot.yaml`.
2. Build a manifest: sorted list of `(posix_relpath, sha256_hex, size_bytes)`.
3. `freeze_hash = sha256(canonical JSON of the manifest)`.
4. Write `<wave_dir>/wave.lock.json` (`{"schema_version": 1, "freeze_hash": ...,
   "files": [...], "frozen_at": ...}`), record hash + task manifest hashes in the DB,
   transition wave to `frozen`.

`wave.verify_freeze(wave_dir)` re-hashes and compares; the runner calls it before every
run against a frozen wave and refuses to run on mismatch (exit 3). This is the
tamper-evidence that makes later disclosure auditable.

### 14.3 Retire and export

- `crunch wave retire <wave-id>`: transitions to `retired` (after the publication's
  disclosure window, e.g. 3–6 months — the harness does not enforce calendar policy).
- `crunch wave export <wave-id> --out DIR` builds a disclosure bundle:

```
export/<wave-id>/
├── wave.lock.json           # original freeze manifest (proof of content)
├── tasks/...                # full task content INCLUDING verifiers and context
├── runs/...                 # every run dir (§10.2) for this wave, secrets re-redacted
├── results.csv              # all run rows for this wave from the DB
├── pricing.snapshot.yaml    # prices used
└── EXPORT.json              # harness_version, export time, freeze-hash verification result
```

Export re-runs the redaction pass (§19) over every text artifact as a belt-and-braces
step and fails (exit 1) if any secret pattern remains.

---

## 15. Report Generator

`crunch report` (§16) reads only the SQLite store, aggregates per cell
(wave × task-set × agent × model × strategy), and writes into `--out DIR`:

- `report.md` — publication-ready Markdown: one summary table per wave with columns
  `agent | model | strategy | n | pass_rate | mean_score | mean_cost_usd |
  cost_per_resolved_usd | mean_tokens_in | mean_tokens_out | pass_variance`, plus a
  per-task breakdown table, plus a data-hygiene appendix (excluded infra_error /
  needs_review counts, flagged tasks).
- Charts, each as both PNG (300 dpi) and SVG: `pass_rate.{png,svg}` (grouped bars),
  `cost_per_resolved.{png,svg}` (bars; cells with zero passes rendered as annotated
  "∞"), `tokens.{png,svg}` (stacked in/out bars), `variance.{png,svg}` (pass rate across
  repeats, error bars = Wilson 95% interval; score stdev where partial credit).

Definitions (normative): `pass_rate = passed / (passed + failed)`;
`cost_per_resolved = sum(cost of ALL counted runs in cell) / passed_count`
(infinite when `passed_count = 0`); `infra_error` and `needs_review` rows and flagged
tasks are excluded from all denominators. Filters: `--wave`, `--agent`, `--model`,
`--strategy` (all repeatable, AND across dimensions, OR within).

---

## 16. CLI Reference

Entry point: `crunch` (installed via `[project.scripts]`). Global options:
`--config PATH` (default: `$CRUNCH_CONFIG` else `./crunch.toml`), `--verbose`.

Global exit codes: `0` success · `1` unexpected internal error · `2` usage/config error
(bad flags, missing pricing, unknown agent kind) · `3` validation failure (task/wave
invalid, freeze mismatch) · `4` infra failure after exhausted retries · `5` doctor found
problems.

| Command | Arguments / flags | Notes | Example |
|---|---|---|---|
| `crunch db init` | — | Create/upgrade schema; idempotent. | `crunch db init` |
| `crunch doctor` | — | Checks: docker reachable, config paths exist/writable, DB openable, every configured agent's `env_passthrough` vars set, pricing entries for all agent models. Exit 5 on any failure, listing each. | `crunch doctor` |
| `crunch task validate` | `TASK_DIR` | Prints each validation error on its own line; exit 3 if any. | `crunch task validate ~/crunch-data/waves/wave-001/tasks/fix-evict` |
| `crunch task flag` | `WAVE_ID TASK_ID --reason TEXT` | Manually flag a task (excluded from reports). | `crunch task flag wave-001 fix-evict --reason "verifier depends on wall clock"` |
| `crunch wave create` | `WAVE_ID` | Scaffolds `<waves_dir>/<wave-id>/wave.yaml` + `tasks/`, inserts DB row (`draft`). Exit 2 if exists. | `crunch wave create wave-001` |
| `crunch wave freeze` | `WAVE_ID` | Validates every task, snapshots pricing, writes `wave.lock.json`, records hash, → `frozen`. Exit 3 on validation error. | `crunch wave freeze wave-001` |
| `crunch wave retire` | `WAVE_ID` | → `retired`. Exit 2 if not `frozen`. | `crunch wave retire wave-001` |
| `crunch wave export` | `WAVE_ID --out DIR` | Builds disclosure bundle (§14.3); marks `disclosed`. Exit 3 on freeze-hash mismatch, 1 on residual secrets. | `crunch wave export wave-001 --out ~/crunch-data/exports` |
| `crunch run` | `--wave W --task T --agent A --model M --strategy S [--run-index I=0] [--keep-failed-workspace]` | One cell run end-to-end. Exit 0 whether the agent passes or fails (a recorded result is success for the harness); 4 if infra retries exhausted. | `crunch run --wave wave-001 --task fix-evict --agent claude-code --model claude-sonnet-4-6 --strategy agents_md` |
| `crunch matrix run` | `MATRIX_YAML [--resume] [--dry-run]` | Expand + validate + execute sequentially. `--dry-run` prints the cell plan and exits 0. | `crunch matrix run configs/matrix.example.yaml --resume` |
| `crunch report` | `--out DIR [--wave W]... [--agent A]... [--model M]... [--strategy S]...` | §15. Exit 2 if the filter matches zero runs. | `crunch report --out reports/2026-07 --wave wave-001 --strategy none --strategy agents_md` |

---

## 17. Config File Formats (annotated examples)

### 17.1 Agent config — `configs/agents/claude-code.yaml`

```yaml
schema_version: 1
name: claude-code            # unique agent id; appears in run identity and reports
kind: claude_code            # adapter key registered in agents/registry.py
models:                      # models this agent is allowed to run (matrix-validated)
  - claude-sonnet-4-6
  - claude-opus-4-8
env_passthrough:             # host env vars forwarded into the agent container; values
  - ANTHROPIC_API_KEY        #   are NEVER logged, stored, or written to any workspace
api_endpoints:               # domains allowed through the egress proxy (exact-host match)
  - api.anthropic.com
  - statsig.anthropic.com    # telemetry endpoint the CLI requires; keep the list tight
extra:                       # adapter-specific string settings (all optional)
  cli_version: "2.1.14"      # pinned CLI version; install script + runtime check use this
  permission_flag: "--dangerously-skip-permissions"  # container is the sandbox (§19)
```

### 17.2 Task manifest — `task.yaml`

```yaml
schema_version: 1
task_id: fix-cache-eviction   # must equal the directory name; ^[a-z0-9][a-z0-9-]{1,63}$
title: "Fix LRU cache eviction off-by-one"
repo:                         # EXACTLY ONE of the two forms:
  git_url: "https://github.com/example/cachelib.git"
  commit: "8f3a1c2d9e4b5a6f7c8d9e0f1a2b3c4d5e6f7a8b"   # full 40-char SHA, required
  # tarball: repo.tar.gz                # alternative: in-task-dir tarball
  # tarball_sha256: "ab12..."           #   with mandatory content hash
prompt_file: prompt.md        # agent-visible natural-language prompt (relative path)
environment:                  # EXACTLY ONE of:
  dockerfile: environment/Dockerfile    # built per task, tagged crunch-task:<task>-<hash>
  # image: "python:3.12-slim@sha256:..."  # or a digest-pinned public image
verifier:
  entrypoint: verifier/verify.sh   # exit 0 = pass, 1 = fail; anything else = infra error
  timeout_seconds: 300             # verifier wall-clock limit
  partial_credit: false            # true → verify.sh must write /verifier-out/score.txt
limits:                       # hard per-run caps; matrix configs may only LOWER these
  wall_clock_seconds: 1800
  max_turns: 50
  budget_usd: 5.00
context:                      # optional; strategies requested at run time must exist here
  agents_md: context/AGENTS.md
  skills_dir: context/skills
  okf_dir: context/okf
tags: [python, bugfix, medium]   # free-form, reported but not interpreted
```

### 17.3 Run-matrix config — `configs/matrix.example.yaml`

```yaml
schema_version: 1
wave: wave-001                # must be a frozen wave
tasks: all                    # "all" or an explicit list: [fix-cache-eviction, add-retry]
agents:                       # (agent, model) pairs; each model must be in the agent's
  - agent: claude-code        #   config `models` list AND in pricing.yaml
    model: claude-sonnet-4-6
  - agent: codex-cli
    model: gpt-5.3-codex
  - agent: opencode
    model: "deepseek/deepseek-v3.2"
strategies: [none, agents_md, skills]   # first-class matrix dimension (§7)
runs_per_cell: 5              # N repeats per cell → variance reporting
limit_overrides:              # optional; may only LOWER task limits, else exit 2
  budget_usd: 3.00
```

### 17.4 Harness global config — `crunch.toml` (template: `crunch.toml.example`)

```toml
schema_version = 1

[paths]
waves_dir     = "~/crunch-data/waves"    # private wave content (never in the public repo)
runs_dir      = "~/crunch-data/runs"     # per-run artifacts (§10.2)
db_path       = "~/crunch-data/results.db"
git_cache_dir = "~/crunch-data/git-cache"  # host-side mirror clones of base repos
agents_dir    = "configs/agents"         # agent config YAMLs
pricing_file  = "configs/pricing.yaml"

[docker]
binary        = "docker"                 # or "podman" if CLI-compatible; unsupported officially
memory        = "8g"                     # agent container memory cap
cpus          = 4.0                      # agent container CPU cap
pids_limit    = 4096

[retry]                                  # infra failures only (§18)
max_infra_retries = 2                    # attempts = 1 + retries
backoff_seconds   = 30                   # base for exponential backoff: 30, 60

[artifacts]
keep_workspace_tarball = true            # §8.1 DECISION
```

---

## 18. Error Handling and Failure Taxonomy

### 18.1 Taxonomy (normative)

| Class | Meaning | `status` | `failure_detail` | Counted in pass-rate denominator? | Retried? |
|---|---|---|---|---|---|
| Agent failure | Agent ran to completion (or hit a limit) and the verifier failed | `failed` | `verifier_failed` \| `timeout` \| `turn_limit` \| `budget_exceeded` | **Yes** (a loss) | No |
| Agent crash — agent's fault | Agent CLI exited non-zero due to its own behavior after producing a parseable transcript | `failed` | `agent_crash` | Yes | No |
| Infra failure | Container failed to build/start, docker daemon error, proxy failure, model API 5xx/429-exhausted, agent CLI crashed before producing any transcript event, verifier exit code ∉ {0,1} or verifier timeout | `infra_error` | `container_error` \| `api_error` \| `agent_crash` \| `verifier_error` | **No — never counted as a loss** | **Yes** |
| Verifier flake | Two verifier passes on the identical final workspace disagreed | `needs_review` | `verifier_flake` | No — task flagged for review | No (human reviews the task) |

Disambiguation rule for agent crashes: if the raw stdout contains at least one parseable
transcript event, the crash is attributed to the agent (`failed`/`agent_crash`);
otherwise to infra (`infra_error`/`agent_crash`). API errors are recognized by adapter-
specific patterns on stderr (HTTP 5xx, connection reset, rate-limit-exhausted).

### 18.2 Retry policy

- Only `infra_error` attempts are retried; agent failures never are (repeats come from
  `runs_per_cell`, not retries).
- Max `retry.max_infra_retries` retries (default 2 → 3 attempts total), exponential
  backoff `backoff_seconds * 2^(attempt-1)` (30 s, 60 s) between attempts.
- Every attempt is recorded append-only with an incremented `attempt`; invalid attempts
  keep `status='infra_error'` forever and are excluded from reports.
- If retries are exhausted the run stays `infra_error`, the CLI exits 4 (single run) or
  logs and continues (matrix mode), and the cell shows as missing data in reports.

### 18.3 Verifier flake handling

On verdict disagreement between the two verifier executions (§9 step 5): record run as
`needs_review`/`verifier_flake`, call `store.flag_task(wave_id, task_id, reason)`.
Flagged tasks are excluded from every report aggregate and listed in the report's
data-hygiene appendix until a human either fixes the verifier (requires a new wave — a
frozen wave is immutable) or unflags editorially.

### 18.4 Exceptions

`errors.py` hierarchy (all inherit `CrunchError(Exception)`):
`ConfigError` (exit 2), `TaskValidationError(errors: list[str])` (exit 3),
`WaveStateError` (exit 2/3 per command table), `DockerError`, `AgentInvocationError`,
`ApiError`, `VerifierError` (all → infra retry path), `DuplicateRunError` (exit 2),
`UnknownAgentKindError` (exit 2). The CLI maps exceptions to exit codes in exactly one
place (`cli.py`); library modules never call `sys.exit` and never print.

---

## 19. Security Notes

1. **Untrusted code containment.** Agent-generated code executes ONLY inside the agent
   container or the verifier container — never on the host. The host-side harness never
   imports, executes, or `eval`s workspace content; it only copies bytes, computes
   hashes/diffs (via `git` subprocess), and parses agent stdout as JSON/text.
2. **API keys.** Provided via host env vars, forwarded only into the agent container
   environment per `env_passthrough`. Never written to: workspaces, run dirs,
   `meta.json`/`metrics.json`, the SQLite store, logs, or exports. `redact.redact(text)`
   is applied to every captured text artifact (transcripts, raw logs, diffs) using the
   secret patterns in GUARDRAILS.md (`sk-ant-...`, `sk-...`, `AKIA...`, bearer tokens,
   plus the *current values* of all passthrough vars); export re-verifies (§14.3).
3. **Egress.** Fail-closed proxy allowlisting (§8.3); verifier containers get
   `--network none`. Nothing in a container can reach the host network, the results
   store, or the wave directory.
4. **Resource abuse.** Memory/CPU/pids caps (§8.2) plus wall-clock kill bound the blast
   radius of runaway agent code.
5. **Verifier secrecy.** §5.3 rules; additionally the prompt mount lives at
   `/crunch/prompt.md` outside the workspace so agents cannot commit it and exports
   cannot leak paths.

---

## 20. Explicit Non-Goals (v1)

- No web UI, dashboard, or leaderboard service — output is Markdown + images.
- No parallel or distributed execution — strictly sequential runs on one machine.
- No support for GUI-based or IDE-embedded agents — CLI agents only.
- No automatic task generation or scraping — tasks are authored by humans.
- No statistical significance testing beyond variance/CI reporting — analysis happens
  editorially.
- No secrets manager integration — env vars only.
- No DB migrations framework — schema v1 only; future versions bump `user_version` with
  hand-written idempotent upgrades.
- No Windows/macOS-native support — Linux with Docker Engine only (macOS may work via
  Docker Desktop but is untested and unsupported).
- No calendar/policy automation for disclosure windows — retiring a wave is a human
  decision.
