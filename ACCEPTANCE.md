# ACCEPTANCE.md — LLM-Judge Rubrics

This file defines, for every task in TASKS.md, a rubric an LLM judge applies to the
implementation diff. The judge receives SPEC.md, the TASKS.md entry, this rubric, and
the full diff (see §Judge Prompt Template at the end).

## Verdict rule (applies to every task)

- Every assertion is labeled **[C]** (critical) or **[N]** (normal).
- Verdict is **PASS** iff: **all [C] assertions pass** AND **≥ 90% of [N] assertions
  pass**. The allowed number of normal failures is `floor(0.1 × normal_total)` — so
  with up to 9 normals none may fail, with 10–19 normals one may fail, and so on.
- An assertion the judge cannot evaluate from the provided material is scored **fail**
  (the implementer's job includes making conformance visible in the diff).
- Every task additionally inherits these five **universal assertions**:
  - U1 [C] The diff contains no new file outside the SPEC §4 layout.
  - U2 [C] No test in the diff mocks or stubs the function/class that the test claims
    to test (mocking *dependencies* is fine; mocking the subject under test is not).
  - U3 [C] Every "Required test" named in the TASKS.md entry exists, and each contains
    at least one `assert` (or `pytest.raises`) that would fail if the described
    behavior regressed — not merely "the code ran without exception".
  - U4 [C] No `# pyright: ignore` / `# noqa` was added without a specific rule name and
    a trailing justification comment.
  - U5 [N] No function added in the diff exceeds 60 lines; no new file exceeds 500 lines.

---

## T01: Project scaffold and toolchain

- A1 [C] `pyproject.toml` pins exactly the dependencies and versions listed in the T01
  interface (typer~=0.16, PyYAML~=6.0, matplotlib~=3.10; dev: pytest~=8.4,
  pytest-cov~=6.2, ruff==0.15.20, basedpyright==1.39.9, pyscn==1.25.0, pre-commit~=4.2)
  and sets `requires-python = ">=3.12,<3.13"`.
- A2 [C] `[project.scripts]` maps `crunch` to `crunch.cli:app`.
- A3 [C] `[tool.basedpyright] typeCheckingMode = "strict"` is set.
- A4 [C] `crunch.__init__.__version__` exists and equals `"1.0.0"`.
- A5 [N] `uv.lock` is committed.
- A6 [N] `.gitignore` covers `.venv/`, `runs/`, `reports/`, `results.db`,
  `__pycache__/`.
- A7 [N] The `docker` pytest marker is declared and deselected by default via `addopts`.
- A8 [N] `tests/test_cli.py` uses `typer.testing.CliRunner`, not `subprocess`.
- Anti-slop:
  - S1 [C] `cli.py` does not implement any subcommand logic beyond `--version` (no
    placeholder/stub subcommands that return fixed values).
  - S2 [C] The version test asserts against `crunch.__version__`, not a hardcoded
    duplicate of the string.
  - S3 [N] No guardrail config file (`.pre-commit-config.yaml`, `ruff.toml`,
    `.pyscn.toml`, `scripts/hooks/*`) was modified.

## T02: Core models and error hierarchy

- A1 [C] All enums exist with exactly the member names AND string values from the T02
  interface (character-for-character match with SPEC §12 CHECK constraints).
- A2 [C] `RunKey`, `RunLimits`, `TokenUsage`, `TranscriptEvent`, `Trajectory`,
  `RunRecord` exist with exactly the listed fields, names, types, and order.
- A3 [C] All dataclasses are declared `@dataclass(frozen=True, slots=True)`.
- A4 [C] `errors.py` defines `CrunchError` and all nine subclasses named in SPEC §18.4,
  and `TaskValidationError` exposes an `errors: list[str]` attribute.
- A5 [C] `model_slug` replaces both `/` and `:` with `-` and does nothing else.
- A6 [N] `RunRecord` fields correspond 1:1 to the SPEC §12 `runs` columns (no extra
  fields, none missing, matching optionality).
- A7 [N] No I/O, docker, sqlite, or yaml import appears in `models.py`/`errors.py`.
- Anti-slop:
  - S1 [C] Enum values are string literals, not computed/auto() values.
  - S2 [C] `test_enums_match_db_values` asserts literal strings (e.g.
    `RunStatus.PASSED.value == "passed"`), not `member.value == member.value`-style
    tautologies.
  - S3 [N] `test_frozen` uses `pytest.raises(FrozenInstanceError)`, not a try/except
    that passes silently.

## T03: Global config loader

- A1 [C] `HarnessConfig` has exactly the fields in the T03 interface with those types.
- A2 [C] `load_config` raises `ConfigError` (never `FileNotFoundError`,
  `KeyError`, or `tomllib.TOMLDecodeError` escaping) for: missing file, bad TOML,
  unknown key, missing required key, wrong `schema_version`.
- A3 [C] Unknown keys are rejected at every level (top level, `[paths]`, `[docker]`,
  `[retry]`, `[artifacts]`), and the error message names the offending key.
- A4 [C] Defaults match SPEC §17.4 exactly (docker/8g/4.0/4096, retries 2, backoff 30,
  keep_workspace_tarball true).
- A5 [N] `~` is expanded on all six path fields.
- A6 [N] `crunch.toml.example` content matches SPEC §17.4 (same keys, same defaults).
- A7 [N] Uses stdlib `tomllib`, not a third-party TOML parser.
- Anti-slop:
  - S1 [C] The loader does not silently ignore unknown keys (no `.get()`-and-move-on
    over the whole table; there is an explicit known-keys check).
  - S2 [C] `test_unknown_key_rejected` asserts the key name appears in the message,
    not just that some exception occurred.
  - S3 [N] No path in the loader or tests is hardcoded to the developer's machine
    (e.g. `/home/...`); tests use `tmp_path`.

## T04: Results store (SQLite)

- A1 [C] The DDL executed by `init_schema` matches SPEC §12 exactly: all three tables,
  all columns, all CHECK constraints, the UNIQUE constraint on the 8-tuple, the index,
  `PRAGMA user_version = 1`.
- A2 [C] `ResultsStore` exposes exactly the methods in the T04 interface with those
  signatures; there is no public method that UPDATEs or DELETEs rows in `runs`.
- A3 [C] `insert_run` translates `sqlite3.IntegrityError` on the UNIQUE constraint into
  `DuplicateRunError`.
- A4 [C] `set_wave_status` enforces the one-way order draft→frozen→retired→disclosed
  and raises `WaveStateError` otherwise.
- A5 [C] `counted_runs` returns only the highest attempt per RunKey, excludes
  `infra_error` and `needs_review` statuses, and excludes runs of flagged tasks.
- A6 [N] Connection opens with WAL journal mode and `foreign_keys=ON`.
- A7 [N] `crunch db init` is idempotent (second invocation exits 0, changes nothing).
- A8 [N] All queries use parameter binding (`?`), never string interpolation of values.
- Anti-slop:
  - S1 [C] `test_counted_runs_excludes_infra_and_flagged` seeds real rows and asserts on
    returned run_ids — it does not merely assert `len(...) > 0`.
  - S2 [C] The wave-status transition check is data-driven in code (ordered list /
    mapping), not a chain that silently allows an unlisted transition.
  - S3 [N] `next_attempt` is computed with SQL `MAX(attempt)`, not by loading all rows
    into Python.

## T05: Task manifest loader and validator

- A1 [C] `validate_task_dir` returns a `list[str]` of ALL problems (it does not stop at
  the first), and `load_task` raises `TaskValidationError` carrying that list.
- A2 [C] Every validation listed in T05 is implemented: schema_version, id regex, id ==
  dirname, exactly-one repo form, 40-hex commit, exactly-one environment form, path
  containment (no `..`/absolute/escaping symlink), verifier entrypoint exists, positive
  limits, tarball top-level `verifier` entry rejected, tags are strings.
- A3 [C] The tarball inspection reads member names only (`tarfile.getnames`/`getmembers`)
  and never extracts during validation.
- A4 [C] `crunch task validate` exits 3 with one error per line on invalid input, 0 on
  valid.
- A5 [C] Dataclass shapes (`RepoRef`, `EnvironmentRef`, `VerifierSpec`,
  `ContextArtifacts`, `Task`) match the T05 interface exactly.
- A6 [N] YAML is loaded with `yaml.safe_load` only.
- A7 [N] Path containment is checked via resolved paths (`Path.resolve()` +
  `is_relative_to`), not string prefix matching.
- A8 [N] `manifest_hash` hashes the raw bytes of `task.yaml` (not a re-serialization).
- Anti-slop:
  - S1 [C] Fixtures include a genuinely broken manifest per failure test — tests do not
    monkeypatch the validator to force errors.
  - S2 [C] The symlink-escape rule is actually tested or the code demonstrably resolves
    symlinks (validator calls `resolve()` before containment check).
  - S3 [N] Error messages identify the offending field/path, not generic "invalid task".

## T06: Docker CLI wrapper

- A1 [C] `DockerClient` and dataclasses match the T06 interface signatures exactly,
  including all keyword-only parameters and defaults.
- A2 [C] `network=None` produces `--network none` (default-deny), and a named network
  produces `--network <name>`.
- A3 [C] Environment variables are delivered via a temp `--env-file` (deleted in
  `finally`); no env var value ever appears in the constructed argv.
- A4 [C] `timeout_seconds` expiry kills the container by name and returns
  `DockerRunResult(timed_out=True)` — it does not raise and does not leave the
  container running.
- A5 [C] `build_image`/`pull_image`/network methods raise `DockerError` containing
  captured stderr on nonzero exit.
- A6 [C] No module other than `dockerio.py` invokes the docker binary (check the whole
  diff/tree: `subprocess` + "docker" appears only here and in the test shim).
- A7 [N] `kill_container`/`remove_container` tolerate already-gone containers (no raise).
- A8 [N] Mounts render as `-v <abs-src>:<target>[:ro]` with `read_only` honored.
- A9 [N] The docker-marked integration test exists and is marked `@pytest.mark.docker`.
- Anti-slop:
  - S1 [C] Unit tests use a fake `docker` executable on PATH recording argv; they do NOT
    monkeypatch `DockerClient`'s own methods.
  - S2 [C] The timeout test uses a shim that actually blocks (sleep) — not a shim that
    exits instantly with a fabricated "timeout" result.
  - S3 [N] `run_container` streams stdout/stderr to the given paths (file handles passed
    to subprocess), not read-all-into-memory-then-write.

## T07: Workspace materializer

- A1 [C] Both repo forms are implemented per the T07 interface postconditions: git form
  via mirror cache + checkout of the exact pinned SHA; tarball form via sha256 check +
  safe extraction + `git init/add/commit`.
- A2 [C] Tarball extraction rejects members with absolute paths or `..` (raises
  `WorkspaceError`) before writing anything.
- A3 [C] Hash mismatch raises `TaskValidationError`; checkout of a missing commit raises
  `WorkspaceError`.
- A4 [C] `compute_diff` includes untracked files (uses `git add -AN` or equivalent
  intent-to-add before diffing) and returns `""` for a clean workspace.
- A5 [C] `WorkspaceError` is added to `errors.py` as a `CrunchError` subclass, and no
  other file outside the T07 scope is modified.
- A6 [N] The clone cache is keyed `repo-<sha256(git_url)[:16]>` under `git_cache_dir`.
- A7 [N] Tests build local repos with `file://` URLs / tmp dirs; no test touches the
  network.
- A8 [N] All git invocations go through one private helper that raises `WorkspaceError`
  with stderr on failure.
- Anti-slop:
  - S1 [C] `test_materialize_git_pinned_commit` adds a NEWER commit to the remote after
    recording the pin and asserts HEAD is still the pinned SHA (proving pinning, not
    just cloning).
  - S2 [C] The cache-hit assertion actually distinguishes hit from miss (marker file,
    fetch counter, or mtime comparison) — not just "second call didn't crash".
  - S3 [N] `archive_workspace` excludes nothing silently (the `.git` dir is included —
    needed for re-verification) or the exclusion is explicit and commented.

## T08: Agent adapter base, registry, and echo agent

- A1 [C] `AgentConfig`, `load_agent_config`, `AgentAdapter` (ABC with the three
  abstract methods + two concrete methods), `ADAPTERS`, `get_adapter` match the T08
  interface exactly.
- A2 [C] `get_adapter` on an unregistered kind raises `UnknownAgentKindError`.
- A3 [C] `AgentAdapter.env` raises `ConfigError` naming the missing variable, and the
  exception message contains no environment *values*.
- A4 [C] Default `context_targets` returns exactly the SPEC §7 default column for all
  four strategies.
- A5 [C] The echo adapter's `build_command` output, executed with plain bash, writes the
  prompt file's content to `ECHO.txt` and prints the exact one-line JSON result from the
  T08 interface; `parse_transcript` round-trips it (turns == 1, cost 0.0, usage
  complete).
- A6 [N] `configs/agents/echo.yaml` parses via `load_agent_config` with
  `env_passthrough: []` and `api_endpoints: []`.
- A7 [N] Registry population is explicit (imports in `registry.py`), not
  import-side-effect magic scattered across modules.
- Anti-slop:
  - S1 [C] `test_echo_end_to_end_local` runs the real bash command via subprocess — it
    does not simulate the command by writing `ECHO.txt` from Python.
  - S2 [C] `parse_transcript` for echo actually parses the stdout file; it does not
    return a hardcoded `Trajectory` ignoring the input.
  - S3 [N] `env()` reads `os.environ` at call time (not captured at import time).

## T09: Secret redaction and transcript I/O

- A1 [C] `Redactor`, `STATIC_PATTERNS`, `write_transcript`, `read_transcript`,
  `count_turns` match the T09 interface exactly.
- A2 [C] `STATIC_PATTERNS` covers all five stated pattern classes (anthropic, openai,
  AWS, GitHub, bearer) and is byte-for-byte in sync with the regexes in
  `scripts/hooks/check_secrets.py`.
- A3 [C] `write_transcript` redacts `content`, `tool_name`, and every string nested
  anywhere inside `raw` (recursive walk over dicts/lists).
- A4 [C] Runtime secret values passed to `Redactor` are removed even when embedded in
  larger strings (substring replacement, not whole-string match).
- A5 [C] `read_transcript` raises `CrunchError` naming the 1-based line number of a
  corrupt line.
- A6 [N] `seq` values are re-sequenced densely from 1 on write.
- A7 [N] Empty strings in `secret_values` are ignored (no redact-everything bug).
- Anti-slop:
  - S1 [C] The redaction test asserts the secret is ABSENT from the written file bytes
    and `[REDACTED]` is present — not merely that `redact()` returned a different
    string.
  - S2 [C] The false-positive test uses realistic code/diff text and asserts
    byte-identity after redaction.
  - S3 [N] Patterns are compiled once at module level, not per call.

## T10: Context-strategy injection

- A1 [C] `inject_context` signature matches T10 exactly and returns the created absolute
  paths.
- A2 [C] A requested strategy whose artifact is missing raises `TaskValidationError`
  naming the task and strategy — there is no fallback to `none`.
- A3 [C] After injection, the workspace diff is empty (injection is committed via
  `commit_all` with message `"crunch: inject context"`).
- A4 [C] OKF injection creates the okf dir copy AND the generated pointer file at every
  file target from `adapter.context_targets`.
- A5 [N] `skills` copies the tree recursively preserving relative structure and bytes.
- A6 [N] `NONE` returns `()` and leaves the workspace byte-identical.
- Anti-slop:
  - S1 [C] Destination paths come from `adapter.context_targets(strategy)` — not
    re-hardcoded inside `contextinject.py`.
  - S2 [C] The commit assertion uses `workspace.compute_diff(ws) == ""`, not just "a
    commit exists".
  - S3 [N] Copying uses `shutil.copytree`/`copy2` (bytes preserved), not text
    read/write that could mangle encodings.

## T11: Verifier runner

- A1 [C] The verifier container is created from the **task image argument** — the string
  passed in — never from a combined/agent image, and with `network=None`.
- A2 [C] The verifier directory is mounted read-only at `/verifier`; the workspace copy
  (not the original) is mounted rw at `/workspace`; `/verifier-out` is mounted for the
  score file.
- A3 [C] Exit 0/1 map to pass/fail; ANY other exit code or a timeout raises
  `VerifierError` (infra path), never a fail verdict.
- A4 [C] Partial credit: score is read from `/verifier-out/score.txt`, validated to
  [0.0, 1.0]; missing/invalid with `partial_credit=True` raises `VerifierError`.
- A5 [C] Flake re-check runs a SECOND fresh container from the same preserved workspace
  and sets `flaky=True` on verdict disagreement.
- A6 [C] The original agent workspace is byte-identical after verification.
- A7 [N] Logs land in `out_dir/r1/` (and `r2/` when re-checked) per SPEC §10.2.
- A8 [N] `recheck_on_fail=False` skips the re-check.
- Anti-slop:
  - S1 [C] Tests assert on the fake DockerClient's recorded call arguments (image,
    network, mount flags) — they don't just check the returned `VerifierResult`.
  - S2 [C] `run_verifier` is exercised directly in tests; the fake replaces
    `DockerClient`, not `run_verifier` internals.
  - S3 [N] Scratch copies use `tempfile` dirs cleaned in `finally`, not fixed paths.

## T12: Example task and example wave fixture

- A1 [C] The example wave matches the SPEC §4/§5.1 layout exactly (all seven files under
  `examples/waves/wave-000-example/`).
- A2 [C] `task.yaml` uses the tarball form with a correct sha256 (recomputed in a test),
  `partial_credit: false`, and the exact limits stated in T12.
- A3 [C] `verify.sh` exits 0 iff `$WORKSPACE_DIR` (default `/workspace`) contains
  `ECHO.txt` whose first line is `ECHO-TASK-SENTINEL`; exits 1 otherwise; no other exit
  codes possible (e.g. `set -u` misfires guarded).
- A4 [C] `prompt.md`'s first line is `ECHO-TASK-SENTINEL`.
- A5 [N] `environment/Dockerfile` is `FROM python:3.12-slim` and installs git.
- A6 [N] `crunch task validate` on the fixture returns success in a test.
- Anti-slop:
  - S1 [C] `test_verify_sh_pass_and_fail` runs the actual script via subprocess with
    both a passing and failing workspace — it does not reimplement the check in Python.
  - S2 [C] The tarball is a real gzipped tar with at least one file (test opens it with
    `tarfile`), not an empty placeholder.
  - S3 [N] `verify.sh` has a shebang and `set -euo pipefail` with the exit-1 path still
    deterministic (explicit `exit 1`, not incidental failure).

## T13: Wave lifecycle — create, freeze, verify-freeze

- A1 [C] `create_wave`, `compute_content_manifest`, `freeze_wave`, `verify_freeze`
  match the T13 interface signatures and semantics exactly.
- A2 [C] The freeze hash is `sha256` over the canonical JSON
  (`separators=(",", ":")`) of the sorted `(relpath, sha256, size)` list, and
  `wave.lock.json` itself is excluded from the manifest.
- A3 [C] `freeze_wave` validates EVERY task first and aggregates all errors; on failure
  the wave stays `draft` and no `wave.lock.json` is left behind.
- A4 [C] Freezing snapshots the pricing file into the wave dir BEFORE hashing (the
  snapshot is part of the manifest).
- A5 [C] Any single-byte change to any file under the wave dir (including verifier
  content) makes `verify_freeze` return `False`.
- A6 [C] Task manifest hashes are recorded via `store.upsert_task` at freeze time.
- A7 [N] `create_wave` validates the wave-id regex and raises `WaveStateError` on
  duplicates (dir or DB row).
- A8 [N] CLI: `wave freeze` exits 3 listing all task errors; `wave retire` on a draft
  wave exits 2.
- Anti-slop:
  - S1 [C] The determinism test computes the hash twice from scratch (fresh walk), not
    by comparing a stored value to itself.
  - S2 [C] The tamper test flips a byte in a *verifier* file specifically (proving
    hidden content is covered by the hash).
  - S3 [N] File walking uses sorted `posix()` relpaths, so hashes are OS-stable.

## T14: Runner core and `crunch run` — walking skeleton

- A1 [C] `execute_attempt` performs the SPEC §8.2 sequence in order: verify-freeze check
  → materialize → inject+commit → ensure task image → ensure combined image → agent
  container → transcript parse+redact → diff+archive → verifier → meta/metrics →
  `insert_run`.
- A2 [C] The prompt is mounted read-only at `/crunch/prompt.md` — outside `/workspace` —
  and the workspace mount is exactly `<run_dir>/workspace → /workspace` rw.
- A3 [C] Container, and any created network, are removed in a `finally` block even when
  the agent run raises.
- A4 [C] `run_dir_for` produces exactly the SPEC §10.2 path shape including
  `model_slug` and `r<run_index>a<attempt>`.
- A5 [C] Runs against non-frozen waves, or frozen waves failing `verify_freeze`, raise
  `WaveStateError` before any container is created.
- A6 [C] Combined-image tag follows SPEC §6.3
  (`crunch-run:<task_image_id[:12]>-<agent_name>-<sha256(install_script)[:12]>`) and the
  build is skipped when `image_exists`.
- A7 [C] Status mapping: verifier pass → `passed`; verifier fail → `failed` +
  `verifier_failed`; agent wall-clock timeout → `failed` + `timeout`.
- A8 [N] `meta.json` includes all fields listed in SPEC §10.2 (RunKey fields, attempt,
  status, failure_detail, timestamps, harness_version, image ids, transcript_schema,
  usage_complete).
- A9 [N] The e2e docker test asserts the prompt file does NOT exist anywhere under the
  final workspace.
- A10 [N] `crunch run` exits 0 for both pass and fail verdicts.
- Anti-slop:
  - S1 [C] The orchestration-order unit test asserts a recorded call sequence on fakes —
    not just that `execute_attempt` returned a record.
  - S2 [C] The agent container env contains only adapter passthrough + proxy vars — the
    runner does not pass the host's full `os.environ`.
  - S3 [C] The verifier receives the task image tag, not the combined image tag
    (asserted in a test).
  - S4 [N] `metrics.json` numbers come from the parsed trajectory, not hardcoded zeros.

## T15: Egress proxy sidecar

- A1 [C] `render_filter_file` emits one anchored, dot-escaped regex per domain
  (`^api\.anthropic\.com$`) and raises `ConfigError` for characters outside
  `[A-Za-z0-9.-]`.
- A2 [C] `render_tinyproxy_conf` sets `FilterDefaultDeny Yes`, `Port 8888`, the filter
  path, and no upstream.
- A3 [C] The proxy container joins BOTH the per-run internal network and the default
  bridge; the agent container joins ONLY the internal network.
- A4 [C] The runner sets `HTTP_PROXY`/`HTTPS_PROXY` to the proxy URL and `NO_PROXY=""`
  in the agent env, only when `api_endpoints` is non-empty; otherwise the agent network
  remains `None`.
- A5 [C] `stop_proxy` is idempotent and invoked from the runner's `finally`.
- A6 [C] The verifier still runs with `network=None` (unchanged by this task).
- A7 [N] The proxy image builds from `images/proxy/Dockerfile` (`alpine:3.20` +
  tinyproxy) and is tagged `crunch-proxy:1`, built only when missing.
- A8 [N] The docker-marked test covers allowed-domain CONNECT success, blocked-domain
  refusal, and no-proxy direct-egress failure.
- Anti-slop:
  - S1 [C] The golden config tests compare full rendered strings, not substring greps
    for a single keyword.
  - S2 [C] The internal network is created with `--internal` (asserted on recorded fake
    argv).
  - S3 [N] Network/container names embed the run_id (no fixed names that collide across
    runs).

## T16: Limits enforcement and failure taxonomy + retries

- A1 [C] `LimitWatcher` matches the T16 interface; `kill` is invoked at most once;
  `breached` reports `TURN_LIMIT` or `BUDGET_EXCEEDED` correctly.
- A2 [C] `classify_failure` implements every SPEC §18.1 row, including the
  parseable-transcript disambiguation for agent crashes and the stderr API-error
  patterns.
- A3 [C] Verifier-pass-wins: a limit breach with a passing verifier records `passed`
  with `failure_detail = NULL`.
- A4 [C] The retry loop retries ONLY `infra_error` outcomes, inserts every attempt
  append-only with incrementing `attempt`, sleeps `backoff * 2**(attempt-1)` via the
  injected `sleep`, and stops after `max_infra_retries`.
- A5 [C] Exhausted retries return the final `infra_error` record without raising; the
  CLI maps it to exit 4.
- A6 [C] A flaky verifier result records `needs_review`/`verifier_flake` AND calls
  `store.flag_task` with a reason containing the run_id.
- A7 [N] `execute_run(...)` accepts `sleep: Callable[[float], None]` and library code
  contains no `time.sleep`.
- A8 [N] Agent failures (timeout/turn/budget/verifier_failed) are never retried.
- Anti-slop:
  - S1 [C] `test_classify_failure_matrix` is parametrized over ALL taxonomy rows with
    distinct expected outputs (not one happy case).
  - S2 [C] The retry test asserts the exact backoff durations captured from the injected
    sleep ([30, 60] with defaults), not merely "sleep was called".
  - S3 [C] Turn counting counts ASSISTANT_MESSAGE events only (a tool-call-heavy fake
    stream must not trigger the turn limit early).
  - S4 [N] Budget tracking accumulates across events (test uses several partial-cost
    events, not one event already over budget).

## T17: Pricing table and cost computation

- A1 [C] `ModelPricing`, `load_pricing`, `compute_cost`, `resolve_cost` match the T17
  interface exactly, including the `(cost, source)` tuple with sources
  `"agent"`/`"pricing_table"`.
- A2 [C] `compute_cost` uses per-Mtok division by 1_000_000 over all four token kinds
  and rounds to 6 decimals.
- A3 [C] `resolve_cost` prefers agent-reported cost; unknown model with no reported cost
  raises `ConfigError` naming the model.
- A4 [C] `configs/pricing.yaml` contains entries for all eight models listed in T17,
  including `echo-1` at zero.
- A5 [N] Loader rejects negative prices and wrong `schema_version` with `ConfigError`.
- A6 [N] Runner stores `cost_usd` and `cost_source` on the record for both paths.
- Anti-slop:
  - S1 [C] `test_compute_cost_arithmetic` asserts an exact hand-computed float (all four
    token kinds nonzero), not `> 0`.
  - S2 [C] Cost math treats cache tokens with their own rates (test would fail if cache
    tokens were priced as input tokens).
  - S3 [N] Prices in `pricing.yaml` are per-Mtok floats, not strings.

## T18: Claude Code adapter

- A1 [C] `ClaudeCodeAdapter.kind == "claude_code"` and it is registered in
  `registry.ADAPTERS`.
- A2 [C] `build_command` includes `--output-format stream-json`, `--max-turns
  <limits.max_turns>`, `--model <model>`, and the configured permission flag; the prompt
  is read from the file at runtime (`$(cat ...)`), its content is not baked into argv.
- A3 [C] `parse_transcript` maps stream-json types to `EventKind` per the T18 table,
  emits separate TOOL_CALL events with `tool_name` for `tool_use` blocks, and extracts
  `TokenUsage` + `reported_cost_usd` from the final result event.
- A4 [C] >20% unparseable stdout lines raises `AgentInvocationError`.
- A5 [C] `context_targets` matches the SPEC §7 claude_code column for all four
  strategies (AGENTS.md + CLAUDE.md pair, `.claude/skills/`, okf variant).
- A6 [C] Missing `extra.cli_version` raises `ConfigError` at construction.
- A7 [N] `install_script` pins the npm package to `extra["cli_version"]` and bootstraps
  node only if absent.
- A8 [N] The fixture transcript is format-faithful stream-json (system init, assistant
  with tool_use, user/tool_result, result with usage + total_cost_usd).
- Anti-slop:
  - S1 [C] The golden parse test asserts the full ordered kind sequence and exact usage
    numbers from the fixture — not just `len(events) > 0`.
  - S2 [C] `parse_transcript` reads the file it is given (test uses a tmp copy;
    would fail if the path were ignored).
  - S3 [N] Skipped-line counting is exercised: fixture with exactly 1 bad line in 10
    parses fine; 8 bad in 10 raises.

## T19: Codex CLI adapter

- A1 [C] `CodexCliAdapter.kind == "codex_cli"`, registered.
- A2 [C] `build_command` includes `codex exec`, `--model <model>`, `--json`,
  `--skip-git-repo-check`, `--sandbox danger-full-access`, prompt via `$(cat ...)`.
- A3 [C] `parse_transcript` yields `reported_cost_usd is None` and usage from the last
  usage-bearing event.
- A4 [C] >20% garbage rule enforced (`AgentInvocationError`).
- A5 [C] Default `context_targets` (SPEC §7 codex column) for all four strategies.
- A6 [N] Config passes `OPENAI_API_KEY` through and allowlists `api.openai.com`.
- A7 [N] Missing `extra.cli_version` → `ConfigError`.
- Anti-slop:
  - S1 [C] Golden parse asserts ordered kinds + usage numbers from the codex fixture.
  - S2 [C] The fixture contains codex-shaped events (command execution, token_count),
    not a copy of the Claude fixture with renamed fields left inconsistent.
  - S3 [N] No code path fabricates a cost for codex (grep: no `cost_usd=` literal other
    than `None` in the adapter).

## T20: opencode adapter

- A1 [C] `OpencodeAdapter.kind == "opencode"`, registered.
- A2 [C] `build_command` composes the model as `<extra["provider"]>/<model>` and reads
  the prompt from the file.
- A3 [C] When the log carries no token totals, `parse_transcript` returns
  `TokenUsage(0,0,0,0, complete=False)` (never fabricated numbers).
- A4 [C] Missing `extra.provider` raises `ConfigError`; garbage input raises
  `AgentInvocationError`.
- A5 [N] Config passes `OPENROUTER_API_KEY`/`FIREWORKS_API_KEY` and allowlists
  `openrouter.ai` + `api.fireworks.ai`.
- A6 [N] `install_script` pins via `extra["cli_version"]`.
- Anti-slop:
  - S1 [C] `test_usage_incomplete_marked` asserts `complete is False` AND all-zero
    tokens (catches fabricated usage).
  - S2 [C] Golden parse of the opencode fixture asserts ordered kinds.
  - S3 [N] Provider prefix is not hardcoded to `openrouter` anywhere outside the config
    default.

## T21: Matrix expansion and sequential executor

- A1 [C] `MatrixSpec`, `MatrixCell`, `MatrixSummary`, `load_matrix`, `expand_matrix`,
  `effective_limits`, `run_matrix` match the T21 interface exactly.
- A2 [C] Expansion is deterministic sorted order (task_id, agent, model, strategy,
  run_index) and complete (tasks × pairs × strategies × runs_per_cell).
- A3 [C] ALL SPEC §13 validations run before the first execution: frozen wave, model in
  agent config, model in pricing, strategy artifact exists per task, overrides only
  lower.
- A4 [C] `--resume` skips cells with `store.has_valid_run` at the current
  harness_version; infra-only cells are re-run.
- A5 [C] A `CrunchError` from one cell is caught, counted in
  `MatrixSummary.infra_error`, and later cells still execute.
- A6 [C] `--dry-run` performs zero docker calls and zero store writes.
- A7 [N] `configs/matrix.example.yaml` matches SPEC §17.3.
- A8 [N] `effective_limits` raising any limit raises `ConfigError` naming the field.
- Anti-slop:
  - S1 [C] The 90-cell expansion test asserts the exact count AND spot-checks first/last
    cells — not just `len() == 90`.
  - S2 [C] `run_matrix` iterates cells calling `execute_run`; tests fake `execute_run`,
    not `run_matrix` itself.
  - S3 [C] The crash-continuation test asserts cells AFTER the failing one were executed
    (ordered call log).
  - S4 [N] KeyboardInterrupt is NOT swallowed by the per-cell catch (explicit re-raise
    or `except CrunchError` only).

## T22: Report aggregation and Markdown tables

- A1 [C] `CellAggregate`, `wilson_interval`, `aggregate`, `per_task_rows`,
  `render_markdown` match the T22 interface exactly.
- A2 [C] `pass_rate = passed / (passed + failed)` and
  `cost_per_resolved = sum(all counted costs) / passed`, `None` when `passed == 0` —
  exactly SPEC §15.
- A3 [C] `aggregate` raises `ValueError` if given a record with status `infra_error` or
  `needs_review` (defensive contract).
- A4 [C] The Markdown summary table has exactly the SPEC §15 column set and renders `∞`
  for zero-pass cells.
- A5 [C] The data-hygiene appendix reports infra_error runs, needs_review runs, and
  flagged tasks.
- A6 [N] `wilson_interval(0, 0) == (0.0, 1.0)`; known value for (5, 10) within 1e-3.
- A7 [N] CLI writes `report.md` under `--out` and exits 2 on zero-match filters.
- Anti-slop:
  - S1 [C] The hand-computed test pins exact floats (pass_rate 0.6, exact
    cost_per_resolved), not approximate `> 0` checks.
  - S2 [C] Variance is the sample variance of 0/1 outcomes (test with known outcome
    vector, e.g. [1,1,0] → 1/3), not a stub returning 0.0.
  - S3 [N] Markdown is built from data structures (loop over aggregates), not one giant
    f-string with hardcoded example rows.

## T23: Report charts

- A1 [C] `render_all_charts` writes all 8 files (4 charts × png+svg) and returns their
  paths; empty input raises `ValueError`.
- A2 [C] `matplotlib.use("agg")` is set at module level before any pyplot import.
- A3 [C] PNGs are written at 300 dpi; files verified non-empty with correct magic bytes
  in tests.
- A4 [C] Zero-pass cells in the cost chart are annotated `∞`, not silently dropped or
  plotted as 0.
- A5 [N] Variance chart draws Wilson-interval error bars from `pass_ci_low/high`.
- A6 [N] Every figure is closed after saving (`plt.get_fignums() == []` post-render).
- Anti-slop:
  - S1 [C] Tests check file signatures (`\x89PNG`, `<svg`) — not just `Path.exists()`.
  - S2 [C] Chart data comes from the `CellAggregate` inputs (test with two distinct
    fixtures produces different SVG bytes).
  - S3 [N] No `plt.show()` anywhere.

## T24: Wave retire integration + disclosure export

- A1 [C] `export_wave` performs the eight T24 steps in order, including refusing
  non-retired/disclosed waves (`WaveStateError`) and refusing tampered waves
  (freeze-hash re-verification).
- A2 [C] The bundle contains the full SPEC §14.3 layout: wave.lock.json, tasks incl.
  verifier and context dirs, all run dirs, results.csv, pricing.snapshot.yaml,
  EXPORT.json.
- A3 [C] The redaction sweep scans every text file in the bundle and, on any hit, raises
  `SecretLeakError` AND deletes the partial bundle directory.
- A4 [C] `results.csv` contains every runs-table column with a header row, and its row
  count equals the DB's rows for that wave.
- A5 [C] Successful export transitions the wave to `disclosed`.
- A6 [N] `SecretLeakError` is added to `errors.py` as a `CrunchError` subclass; CLI maps
  it to exit 1 and `WaveStateError` to exit 2/3 per SPEC §16.
- A7 [N] Binary/oversized files (>10 MiB or non-UTF-8) are skipped by the sweep without
  crashing.
- Anti-slop:
  - S1 [C] The secret test plants a realistic key (`sk-ant-` + 10+ chars) inside a run
    log fixture and asserts BOTH the raise and the absence of the bundle dir.
  - S2 [C] results.csv is generated from a store query, not by copying a fixture CSV.
  - S3 [N] The copy preserves the verifier directory (test asserts a verifier file's
    bytes survive into the bundle — disclosure includes hidden tests by design).

## T25: `crunch doctor` and `crunch task flag`

- A1 [C] `run_doctor` returns the checks in the T25 order with the specified naming
  scheme (`agent_env:<name>`, `pricing:<agent>/<model>`).
- A2 [C] `DoctorCheck.detail` never contains env var values (only names); a test greps
  the full output against a planted value.
- A3 [C] CLI exits 5 iff any check failed, 0 otherwise; one line per check.
- A4 [C] Each failure mode (docker down, unwritable path, missing env var, pricing gap)
  flips exactly its own check.
- A5 [N] `task flag` writes via `store.flag_task` and exits 2 for unknown tasks.
- A6 [N] Doctor performs no writes except a temp write-probe in each configured dir,
  removed afterwards.
- Anti-slop:
  - S1 [C] The docker check calls the (fake) docker binary — it does not just check the
    binary exists on PATH.
  - S2 [C] Tests toggle one failure at a time and assert the other checks stay `ok`
    (catches a stub returning all-pass/all-fail).
  - S3 [N] Check names are stable strings usable in scripts (asserted literally).

## T26: End-to-end hardening pass and README

- A1 [C] `test_e2e_matrix_report_export` performs the full chain (freeze → matrix 2×2×2
  → 4 passed rows → report.md + 8 charts → retire → export) with assertions at every
  stage.
- A2 [C] The resume test proves idempotence: second `--resume` invocation executes 0
  runs (summary.skipped == total).
- A3 [C] Non-docker suite passes with coverage ≥ 80%.
- A4 [C] No new features or config surface added (diff contains only tests, README, and
  `fix(T26):` commits).
- A5 [N] `test_readme_commands_exist` extracts `crunch ...` invocations from README and
  runs each with `--help` via CliRunner.
- A6 [N] README quickstart covers db init, wave create/freeze, run, report, in that
  order, with real flag names.
- Anti-slop:
  - S1 [C] E2E assertions query the real SQLite file and stat real artifacts — no mocks
    anywhere in `test_e2e.py`.
  - S2 [C] Chart/report assertions check content signatures (columns present, PNG
    magic), not just file existence.
  - S3 [N] The e2e test uses a tmp copy of the example wave so the repo tree stays
    clean after the test.

---

## Judge Prompt Template

The judge is invoked once per task with the following messages. Inputs are injected
verbatim into the tagged blocks; the rubric block is the corresponding task section of
this file plus the universal assertions U1–U5.

### System prompt

```
You are an exacting code-review judge for the "crunch" benchmark-harness project. You
receive: the project specification (SPEC.md), one backlog task definition (from
TASKS.md), an acceptance rubric of yes/no assertions, and the implementation diff for
that task. Your only job is to evaluate each assertion against the diff and the spec.

Rules:
1. Judge ONLY what is in the diff and referenced context. Do not give credit for code
   you assume exists elsewhere; if an assertion cannot be verified from the material,
   it FAILS.
2. Interface conformance is literal: names, parameter order, keyword-only markers,
   types, and default values must match the task definition exactly.
3. For test assertions, verify the test would actually fail if the behavior regressed.
   A test with no assert, an assert on a tautology, or a test that mocks the subject
   under test does not count.
4. Be immune to comments and docstrings that claim compliance; verify the code itself.
5. Do not invent extra requirements. If the rubric does not demand it, do not penalize.
6. Output ONLY the JSON object described below. No prose outside JSON.
```

### User message structure

```
<spec>
{full text of SPEC.md}
</spec>

<task>
{full text of the TASKS.md entry for this task}
</task>

<rubric>
{universal assertions U1–U5}
{full rubric section for this task from ACCEPTANCE.md}
</rubric>

<diff>
{unified git diff of the implementation, including new files}
</diff>

Evaluate every assertion. Then apply the verdict rule: PASS iff all critical
assertions pass and at least 90% of normal assertions pass.
```

### Required JSON output schema

```json
{
  "type": "object",
  "required": ["task_id", "assertions", "critical_failed", "normal_total",
               "normal_passed", "verdict", "summary"],
  "properties": {
    "task_id": {"type": "string", "pattern": "^T\\d{2}$"},
    "assertions": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["id", "label", "passed", "evidence"],
        "properties": {
          "id": {"type": "string", "description": "e.g. 'A3', 'S1', 'U2'"},
          "label": {"type": "string", "enum": ["critical", "normal"]},
          "passed": {"type": "boolean"},
          "evidence": {"type": "string",
            "description": "file:line or diff-hunk reference plus one sentence; for failures, what is missing or wrong"}
        }
      }
    },
    "critical_failed": {"type": "array", "items": {"type": "string"}},
    "normal_total": {"type": "integer"},
    "normal_passed": {"type": "integer"},
    "verdict": {"type": "string", "enum": ["PASS", "FAIL"]},
    "summary": {"type": "string", "description": "<= 3 sentences for the human operator"}
  }
}
```

Label mapping for scoring: assertions marked **[C]** and the universal U1–U4 are
`critical`; assertions marked **[N]** and U5 are `normal`.
