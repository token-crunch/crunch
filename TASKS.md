# TASKS.md — Implementation Backlog

Read SPEC.md first. Section references (§) below point into SPEC.md. Every task is sized
for one session (~100–400 changed lines). The interfaces given here are **binding**: an
implementation whose public signatures differ fails acceptance (see ACCEPTANCE.md).

General rules applying to EVERY task (assumed, not repeated per task):

- All code lives inside the layout in SPEC §4. New files anywhere else fail the layout hook.
- `basedpyright` strict, `ruff`, and all pre-commit hooks must pass (GUARDRAILS.md).
- Library modules never `print()` and never call `sys.exit()` — only `cli.py` does (§18.4).
- Every public function/method is fully type-annotated; dataclasses are
  `@dataclass(frozen=True, slots=True)` unless stated otherwise.
- Tests go in `tests/test_<module>.py`. Tests must not require Docker or the network
  unless marked `@pytest.mark.docker` (those are excluded at pre-commit, run in CI/full
  runs — see GUARDRAILS.md §6).
- Commit messages: `feat(Txx): ...` / `fix(Txx): ...` etc. (conventional commits + task ID).

## Dependency graph (summary)

```
T01 → T02 → {T03, T04, T05, T06, T07, T08, T09}   (all seven parallelizable)
T05+T08 → T10        T05+T06 → T11        T05 → T12       T04+T05 → T13
{T03..T13} → T14 (walking skeleton)
T14 → {T15, T16, T18}   T09 → T17   T08+T09 → {T19, T20, T21} (parallelizable)
T13+T14+T16 → T22       T04 → T23 → T24       T13+T14 → T25       everything → T26
```

Walking skeleton milestone: after **T14**, `crunch run` solves the example echo task
end-to-end (materialize → inject → agent container → diff → verifier → SQLite row).

---

## T01: Project scaffold and toolchain

**Dependencies:** none.

**Context.** Create the repository skeleton exactly as SPEC §4 so every later task has a
home, and wire the quality gates from GUARDRAILS.md so all subsequent commits are gated.
The guardrail config files (`.pre-commit-config.yaml`, `ruff.toml`, `.pyscn.toml`,
`scripts/hooks/*.py`) already exist in the repo — do not rewrite them, only make the
project pass them. Governing sections: SPEC §3 (pinned technology), §4 (layout).

**Scope.** Create: `pyproject.toml`, `uv.lock` (via `uv lock`), `.python-version`,
`.gitignore`, `README.md`, `src/crunch/__init__.py`, `src/crunch/cli.py` (typer app with
only a `--version` callback for now), empty packages `src/crunch/report/__init__.py`,
`src/crunch/agents/__init__.py`, `tests/conftest.py` (empty fixtures file),
`tests/test_cli.py`, `images/README.md`. OUT of scope: any business logic, any other
module, editing guardrail configs.

**Interfaces.**

- `pyproject.toml`: `[project] name = "crunch"`, `requires-python = ">=3.12,<3.13"`,
  dependencies `typer~=0.16`, `PyYAML~=6.0`, `matplotlib~=3.10`; dev group `pytest~=8.4`,
  `pytest-cov~=6.2`, `ruff==0.15.20`, `basedpyright==1.39.9`, `pyscn==1.25.0`,
  `pre-commit~=4.2`;
  `[project.scripts] crunch = "crunch.cli:app"`; `[tool.basedpyright]
  typeCheckingMode = "strict"`; `[tool.pytest.ini_options] markers = ["docker: requires
  Docker daemon"]`, `addopts = "-m 'not docker'"` overridable.
- `src/crunch/__init__.py`: `__version__: str = "1.0.0"` (this is `harness_version`).
- `cli.py`: `app = typer.Typer(no_args_is_help=True)`; `crunch --version` prints
  `crunch <__version__>` and exits 0.

**Definition of done.**

- `uv sync` succeeds from a clean checkout; `uv run crunch --version` prints the version.
- `uv run pre-commit run --all-files` passes on the scaffold.
- `.gitignore` covers `.venv/`, `runs/`, `reports/`, `results.db`, `__pycache__/`, `dist/`.
- Directory tree matches SPEC §4 for everything this task creates.

**Required tests** (`tests/test_cli.py`).

- `test_version_flag`: `typer.testing.CliRunner` invokes `--version`; asserts exit code 0
  and that `crunch.__version__` appears in output.
- `test_unknown_command_fails` (failure path): invoking `crunch definitely-not-a-command`
  exits non-zero and prints usage/error text.

---

## T02: Core models and error hierarchy

**Dependencies:** T01.

**Context.** Every other module shares these enums, frozen dataclasses, and exceptions;
getting them exactly right prevents integration drift. Governing sections: SPEC §7
(ContextStrategy), §10.1 (transcript/Trajectory), §12 (run columns), §18 (taxonomy,
exceptions).

**Scope.** Create `src/crunch/models.py`, `src/crunch/errors.py`, `tests/test_models.py`,
`tests/test_errors.py`. OUT of scope: any I/O, any DB code, any docker code.

**Interfaces** (`models.py`) — exact names and members:

```python
class ContextStrategy(enum.StrEnum):
    NONE = "none"; AGENTS_MD = "agents_md"; SKILLS = "skills"; OKF = "okf"

class RunStatus(enum.StrEnum):
    PASSED = "passed"; FAILED = "failed"; INFRA_ERROR = "infra_error"; NEEDS_REVIEW = "needs_review"

class FailureDetail(enum.StrEnum):
    VERIFIER_FAILED = "verifier_failed"; TIMEOUT = "timeout"; TURN_LIMIT = "turn_limit"
    BUDGET_EXCEEDED = "budget_exceeded"; AGENT_CRASH = "agent_crash"
    CONTAINER_ERROR = "container_error"; API_ERROR = "api_error"
    VERIFIER_ERROR = "verifier_error"; VERIFIER_FLAKE = "verifier_flake"

class WaveStatus(enum.StrEnum):
    DRAFT = "draft"; FROZEN = "frozen"; RETIRED = "retired"; DISCLOSED = "disclosed"

class EventKind(enum.StrEnum):
    SYSTEM = "system"; USER_MESSAGE = "user_message"; ASSISTANT_MESSAGE = "assistant_message"
    TOOL_CALL = "tool_call"; TOOL_RESULT = "tool_result"; RESULT = "result"

@dataclass(frozen=True, slots=True)
class RunKey:
    wave_id: str; task_id: str; agent: str; model: str
    context_strategy: ContextStrategy; run_index: int; harness_version: str

@dataclass(frozen=True, slots=True)
class RunLimits:
    wall_clock_seconds: int; max_turns: int; budget_usd: float

@dataclass(frozen=True, slots=True)
class TokenUsage:
    input_tokens: int; output_tokens: int
    cache_read_tokens: int; cache_write_tokens: int
    complete: bool

@dataclass(frozen=True, slots=True)
class TranscriptEvent:
    seq: int; kind: EventKind; content: str
    tool_name: str | None; raw: Mapping[str, object]

@dataclass(frozen=True, slots=True)
class Trajectory:
    events: tuple[TranscriptEvent, ...]
    usage: TokenUsage
    reported_cost_usd: float | None
    turns: int

@dataclass(frozen=True, slots=True)
class RunRecord:  # exactly the runs-table columns of SPEC §12, same names/types
    run_id: str; wave_id: str; task_id: str; agent: str; model: str
    context_strategy: ContextStrategy; run_index: int; attempt: int
    harness_version: str; status: RunStatus; failure_detail: FailureDetail | None
    score: float | None
    input_tokens: int | None; output_tokens: int | None
    cache_read_tokens: int | None; cache_write_tokens: int | None
    cost_usd: float | None; cost_source: str | None
    wall_seconds: float | None; turns: int | None
    run_dir: str; started_at: str; finished_at: str | None

def model_slug(model: str) -> str:
    """Replace '/' and ':' with '-' (SPEC §10.2)."""
```

`errors.py`: `CrunchError(Exception)`; subclasses `ConfigError`,
`TaskValidationError` (with attribute `errors: list[str]`), `WaveStateError`,
`DockerError`, `AgentInvocationError`, `ApiError`, `VerifierError`,
`DuplicateRunError`, `UnknownAgentKindError` — exactly as SPEC §18.4.

**Definition of done.**

- All symbols above importable from `crunch.models` / `crunch.errors` with exact names.
- Dataclasses hashable and immutable (frozen); enum values match the SQL CHECK
  constraints in SPEC §12 character-for-character.

**Required tests.**

- `test_model_slug`: `"deepseek/deepseek-v3.2"` → `"deepseek-deepseek-v3.2"`,
  `"a:b/c"` → `"a-b-c"`, plain names unchanged.
- `test_enums_match_db_values`: asserts the exact string values listed above.
- `test_frozen` (failure path): assigning to a field of a constructed `RunKey` raises
  `dataclasses.FrozenInstanceError`.
- `test_taskvalidationerror_carries_errors`: constructing
  `TaskValidationError(["a", "b"])` exposes `.errors == ["a", "b"]`.

---

## T03: Global config loader

**Dependencies:** T02. Parallelizable with T04–T09.

**Context.** `crunch.toml` is the single host-side configuration (SPEC §17.4). The loader
expands `~`, applies defaults for the `[docker]`/`[retry]`/`[artifacts]` sections, and
rejects unknown keys so typos fail loudly.

**Scope.** Create `src/crunch/config.py`, `crunch.toml.example` (content = SPEC §17.4
verbatim), `tests/test_config.py`. OUT of scope: creating directories (done by consumers),
agent/pricing/matrix parsing.

**Interfaces.**

```python
@dataclass(frozen=True, slots=True)
class HarnessConfig:
    waves_dir: Path; runs_dir: Path; db_path: Path; git_cache_dir: Path
    agents_dir: Path; pricing_file: Path
    docker_binary: str; docker_memory: str; docker_cpus: float; docker_pids_limit: int
    max_infra_retries: int; backoff_seconds: int
    keep_workspace_tarball: bool

def load_config(path: Path) -> HarnessConfig
    # raises ConfigError: file missing, unparseable TOML, unknown key anywhere,
    # missing required [paths] key, schema_version != 1
```

Defaults when a section/key is absent: exactly the values shown in SPEC §17.4
(`docker`, 8g, 4.0, 4096, 2, 30, true). `[paths]` keys have no defaults except
`agents_dir = "configs/agents"` and `pricing_file = "configs/pricing.yaml"`.

**Definition of done.**

- Loading `crunch.toml.example` (with a temp copy pointing paths at a tmpdir) round-trips
  into a `HarnessConfig` with all fields populated; `~` is expanded via
  `Path.expanduser()`.
- Unknown keys at any level raise `ConfigError` naming the offending key.

**Required tests.**

- `test_load_example_config`: full round-trip as above.
- `test_defaults_applied`: minimal TOML with only `[paths]` required keys → docker/retry/
  artifact defaults match SPEC §17.4.
- `test_unknown_key_rejected` (failure path): TOML containing `[docker] memori = "8g"`
  raises `ConfigError` whose message contains `memori`.
- `test_missing_file` (failure path): nonexistent path raises `ConfigError`, not
  `FileNotFoundError`.

---

## T04: Results store (SQLite)

**Dependencies:** T02. Parallelizable with T03, T05–T09.

**Context.** Append-only SQLite store per SPEC §12; the DDL there is authoritative and
must be embedded verbatim. Also wires the `crunch db init` CLI command (SPEC §16).

**Scope.** Create `src/crunch/store.py`, `tests/test_store.py`; modify `src/crunch/cli.py`
(add `db` sub-app with `init`). OUT of scope: reporting queries beyond those listed,
migrations beyond v1.

**Interfaces.**

```python
class ResultsStore:
    def __init__(self, db_path: Path) -> None       # connects, sets WAL + foreign_keys
    def init_schema(self) -> None                   # idempotent; sets PRAGMA user_version=1
    def close(self) -> None
    def __enter__(self) -> "ResultsStore"
    def __exit__(self, *exc: object) -> None
    def insert_wave(self, wave_id: str) -> None                       # status='draft'
    def set_wave_status(self, wave_id: str, status: WaveStatus,
                        *, freeze_hash: str | None = None) -> None    # enforces one-way order
    def get_wave_status(self, wave_id: str) -> WaveStatus             # raises WaveStateError if absent
    def upsert_task(self, wave_id: str, task_id: str, manifest_hash: str) -> None
    def flag_task(self, wave_id: str, task_id: str, reason: str) -> None
    def flagged_tasks(self, wave_id: str) -> list[tuple[str, str]]    # (task_id, reason)
    def insert_run(self, record: RunRecord) -> None   # raises DuplicateRunError on UNIQUE hit
    def next_attempt(self, key: RunKey) -> int        # 1 + max(attempt) over key, or 1
    def has_valid_run(self, key: RunKey) -> bool      # any row for key with status != 'infra_error'
    def query_runs(self, *, waves: Sequence[str] = (), agents: Sequence[str] = (),
                   models: Sequence[str] = (), strategies: Sequence[ContextStrategy] = ()
                   ) -> list[RunRecord]               # empty seq = no filter on that dim
    def counted_runs(self, *, waves: Sequence[str] = (), agents: Sequence[str] = (),
                     models: Sequence[str] = (), strategies: Sequence[ContextStrategy] = ()
                     ) -> list[RunRecord]
    # counted_runs: highest attempt per (RunKey), excluding status in
    # ('infra_error','needs_review') and excluding flagged tasks — SPEC §12, §15.
```

There is deliberately NO update/delete API for runs.

**Definition of done.**

- `crunch db init` creates the file, applies the SPEC §12 DDL exactly, exits 0; running
  it twice is a no-op.
- Wave status transitions enforce the one-way order draft→frozen→retired→disclosed;
  any backward or skipping-to-same transition raises `WaveStateError`.
- Inserting a duplicate (same UNIQUE tuple) raises `DuplicateRunError`.
- `counted_runs` returns only the max-attempt row per key and filters as specified.

**Required tests.**

- `test_init_schema_idempotent`: init twice; `user_version == 1`; all three tables exist.
- `test_insert_and_query_run`: insert a fully-populated `RunRecord`, read it back
  field-for-field.
- `test_duplicate_run_rejected` (failure path): second insert of same key+attempt raises
  `DuplicateRunError`.
- `test_wave_status_transition_enforced` (failure path): `retired → frozen` raises
  `WaveStateError`.
- `test_counted_runs_excludes_infra_and_flagged`: seed attempt-1 `infra_error` +
  attempt-2 `passed` (only attempt-2 counted); seed a `needs_review` row and a run on a
  flagged task (both excluded).
- `test_next_attempt`: 1 for fresh key; 3 after attempts 1 and 2 exist.

---

## T05: Task manifest loader and validator

**Dependencies:** T02. Parallelizable with T03, T04, T06–T09.

**Context.** Parses `task.yaml` (SPEC §17.2) into frozen dataclasses and enforces the
structural rules of SPEC §5.2 and the verifier-secrecy authoring rules of §5.3 (rule 3).
Wires `crunch task validate` (SPEC §16).

**Scope.** Create `src/crunch/taskspec.py`, `tests/test_taskspec.py`,
`tests/fixtures/tasks/` (a valid minimal task fixture and several broken variants);
modify `cli.py` (add `task` sub-app with `validate`). OUT of scope: docker, workspace
materialization, wave-level logic, the `task flag` command (T26).

**Interfaces.**

```python
@dataclass(frozen=True, slots=True)
class RepoRef:
    git_url: str | None; commit: str | None
    tarball: Path | None; tarball_sha256: str | None

@dataclass(frozen=True, slots=True)
class EnvironmentRef:
    dockerfile: Path | None; image: str | None

@dataclass(frozen=True, slots=True)
class VerifierSpec:
    entrypoint: Path; timeout_seconds: int; partial_credit: bool

@dataclass(frozen=True, slots=True)
class ContextArtifacts:
    agents_md: Path | None; skills_dir: Path | None; okf_dir: Path | None

@dataclass(frozen=True, slots=True)
class Task:
    task_id: str; title: str; task_dir: Path
    repo: RepoRef; prompt_file: Path; environment: EnvironmentRef
    verifier: VerifierSpec; limits: RunLimits
    context: ContextArtifacts; tags: tuple[str, ...]

def validate_task_dir(task_dir: Path) -> list[str]   # [] means valid; one message per problem
def load_task(task_dir: Path) -> Task                # raises TaskValidationError(errors=...)
def manifest_hash(task_dir: Path) -> str             # sha256 hex of task.yaml bytes
```

Validation must cover at minimum: manifest present and `yaml.safe_load`-parseable;
`schema_version == 1`; `task_id` matches `^[a-z0-9][a-z0-9-]{1,63}$` AND equals the
directory name; exactly-one rules for `repo` and `environment`; 40-hex-char commit;
all referenced paths exist, are relative, resolve inside the task dir (reject `..`,
absolute paths, and symlinks escaping the dir); `verifier/verify.sh` (the configured
entrypoint) exists; limits all positive; no top-level `verifier` entry inside a repo
tarball (SPEC §5.3 rule 3 — inspect with `tarfile` names only, never extract to
execute); tags are strings.

**Definition of done.**

- The valid fixture loads into a `Task` whose paths are absolute and inside the fixture dir.
- Each broken fixture yields the expected error message via `validate_task_dir`.
- `crunch task validate <dir>` prints one error per line and exits 3 on any error, 0 when
  valid.

**Required tests.**

- `test_load_valid_task`: field-for-field assertions against the fixture manifest.
- `test_both_repo_forms_rejected` (failure path): manifest with both `git_url` and
  `tarball` → error mentioning `repo`.
- `test_path_escape_rejected` (failure path): `prompt_file: ../../etc/passwd` → error.
- `test_task_id_mismatch_rejected` (failure path): manifest id ≠ dir name → error.
- `test_tarball_with_verifier_dir_rejected` (failure path): tarball containing a
  top-level `verifier/` entry → error citing SPEC §5.3.
- `test_cli_validate_exit_codes`: exit 0 on valid fixture, 3 on broken fixture.

---

## T06: Docker CLI wrapper

**Dependencies:** T02. Parallelizable with T03–T05, T07–T09.

**Context.** All Docker interaction goes through this one subprocess-based module
(SPEC §3 decision, §8.2). Nothing else in the codebase may call `subprocess` with
`docker`. Unit tests fake the binary; real-daemon tests are `@pytest.mark.docker`.

**Scope.** Create `src/crunch/dockerio.py`, `tests/test_dockerio.py`. OUT of scope:
run orchestration, proxy logic, image-tag policy (callers decide tags).

**Interfaces.**

```python
@dataclass(frozen=True, slots=True)
class Mount:
    source: Path; target: str; read_only: bool = False

@dataclass(frozen=True, slots=True)
class DockerRunResult:
    exit_code: int; timed_out: bool; duration_seconds: float

class DockerClient:
    def __init__(self, binary: str = "docker") -> None
    def image_exists(self, tag: str) -> bool
    def build_image(self, context_dir: Path, tag: str, dockerfile: Path | None = None) -> None
    def pull_image(self, ref: str) -> None
    def create_network(self, name: str, *, internal: bool) -> None
    def remove_network(self, name: str) -> None
    def container_ip(self, name: str, network: str) -> str
    def run_container(
        self, image: str, command: Sequence[str], *, name: str,
        mounts: Sequence[Mount] = (), env: Mapping[str, str] | None = None,
        network: str | None = None, workdir: str | None = None,
        memory: str | None = None, cpus: float | None = None,
        pids_limit: int | None = None, timeout_seconds: int | None = None,
        stdout_path: Path | None = None, stderr_path: Path | None = None,
        detach: bool = False,
    ) -> DockerRunResult
    def kill_container(self, name: str) -> None      # tolerates already-gone containers
    def remove_container(self, name: str) -> None    # docker rm -f; tolerates already-gone
```

Behavior: build/pull/network failures raise `DockerError` including the captured stderr;
`run_container` with `timeout_seconds` uses `subprocess.run(..., timeout=)`, and on
`TimeoutExpired` kills the container by name and returns
`DockerRunResult(exit_code=-1, timed_out=True, ...)` (a timeout is NOT an exception —
the runner classifies it, SPEC §8.4). `network=None` means `--network none`
(**DECISION:** default-deny; callers must opt in to any network). Env vars are passed
via `--env KEY` value-less form pulled from a `--env-file` written to a private temp
file deleted in `finally` — never via argv, so secrets don't appear in `ps` (SPEC §19.2).

**Definition of done.**

- Unit tests pass with a fake `docker` shim on PATH (a bash/python script recording argv
  to a file), verifying exact argv construction for each method.
- `@pytest.mark.docker` integration test runs `alpine:3.20` `true` end-to-end.
- Secrets never appear in constructed argv (env-file mechanism verified).

**Required tests.**

- `test_run_container_argv`: fake shim; asserts `--network none` default, mounts as
  `-v src:dst:ro`, memory/cpus/pids flags, workdir, name.
- `test_env_via_env_file`: asserts no env *value* appears in argv and the env-file is
  deleted afterwards.
- `test_timeout_kills_and_reports` (failure path): shim sleeps; `timeout_seconds=1`
  returns `timed_out=True` and the kill subcommand was invoked.
- `test_build_failure_raises` (failure path): shim exits 1 with stderr → `DockerError`
  whose message contains that stderr.
- `test_real_docker_roundtrip` (`@pytest.mark.docker`): run `true` in alpine, exit 0.

---

## T07: Workspace materializer

**Dependencies:** T02, T05. Parallelizable with T03, T04, T06, T08, T09.

**Context.** Turns a task's repo reference into a git workspace at a pinned commit, using
a host-side clone cache so agent containers never need git-host network access; computes
final diffs and snapshots (SPEC §8.1). Git runs host-side via subprocess.

**Scope.** Create `src/crunch/workspace.py`, `tests/test_workspace.py`. OUT of scope:
context injection (T10), containers, anything network-touching in tests (use local
`file://` remotes made in tmpdirs).

**Interfaces.**

```python
def materialize_workspace(task: Task, dest: Path, git_cache_dir: Path) -> None
    # git form: mirror-clone/fetch cache at <git_cache_dir>/repo-<sha256(git_url)[:16]>,
    #   clone from cache into dest, checkout task.repo.commit.
    # tarball form: verify sha256 == tarball_sha256 (raise TaskValidationError otherwise),
    #   safe-extract (reject absolute paths / '..' members), git init+add+commit "crunch: base".
    # postcondition: dest is a git repo with clean status.
def commit_all(workspace: Path, message: str) -> None      # git add -A && git commit --allow-empty
def compute_diff(workspace: Path) -> str                   # git add -AN && git diff HEAD
def archive_workspace(workspace: Path, dest_tar_gz: Path) -> None
```

All git subprocess failures raise `DockerError`? No — **DECISION:** git failures raise a
dedicated `WorkspaceError`; add `WorkspaceError(CrunchError)` to `errors.py` in this task
(the only permitted edit outside the listed files) and treat it as infra in the runner.

**Definition of done.**

- Given a local bare repo fixture (`git init --bare` + pushed commit in a tmpdir,
  `file://` URL), materialization produces a workspace at exactly the pinned commit; a
  second materialization hits the cache (no second full clone — assert via cache dir
  mtimes or fetch marker).
- Tarball form verifies the hash, produces a git repo, and `compute_diff` on an
  untouched workspace returns `""`.
- New untracked files appear in `compute_diff` output (the `-N` behavior).

**Required tests.**

- `test_materialize_git_pinned_commit`: workspace HEAD equals the manifest commit even
  after the remote gains newer commits.
- `test_materialize_tarball_and_diff`: tarball → repo; edit + new file → both in diff.
- `test_tarball_hash_mismatch` (failure path): corrupted tarball raises
  `TaskValidationError`.
- `test_tarball_member_escape_rejected` (failure path): member named `../evil` raises
  `WorkspaceError`.
- `test_missing_commit_fails` (failure path): checkout of absent SHA raises
  `WorkspaceError`.

---

## T08: Agent adapter base, registry, and echo agent

**Dependencies:** T02. Parallelizable with T03–T07, T09.

**Context.** Defines the adapter contract every agent implements (SPEC §6.1–§6.2) plus
the `echo` agent (SPEC §6.4) used by the walking skeleton and all runner tests. The echo
agent needs no network, no API key, and deterministically "solves" the example task by
writing the prompt body to `ECHO.txt`.

**Scope.** Create `src/crunch/agents/base.py`, `src/crunch/agents/registry.py`,
`src/crunch/agents/echo.py`, `configs/agents/echo.yaml`, `tests/test_agents_base.py`,
`tests/test_agent_echo.py`. OUT of scope: real agent adapters (T19–T21), context target
tables beyond defaults + echo.

**Interfaces.**

```python
# agents/base.py
@dataclass(frozen=True, slots=True)
class AgentConfig:
    name: str; kind: str; models: tuple[str, ...]
    env_passthrough: tuple[str, ...]; api_endpoints: tuple[str, ...]
    extra: Mapping[str, str]

def load_agent_config(path: Path) -> AgentConfig     # raises ConfigError (schema_version, unknown keys)

class AgentAdapter(abc.ABC):
    kind: ClassVar[str]
    def __init__(self, config: AgentConfig) -> None      # stores as self.config
    @abc.abstractmethod
    def install_script(self) -> str: ...
    @abc.abstractmethod
    def build_command(self, prompt_path: str, model: str, limits: RunLimits) -> list[str]: ...
    @abc.abstractmethod
    def parse_transcript(self, stdout_path: Path) -> Trajectory: ...
    def context_targets(self, strategy: ContextStrategy) -> tuple[str, ...]:
        # default table from SPEC §7 ("default targets" column)
    def env(self, model: str) -> dict[str, str]:
        # {name: os.environ[name] for name in passthrough}; missing var → ConfigError

# agents/registry.py
ADAPTERS: dict[str, type[AgentAdapter]]              # populated by explicit imports
def get_adapter(config: AgentConfig) -> AgentAdapter # raises UnknownAgentKindError
```

Echo adapter (`kind = "echo"`): `install_script()` returns `""`;
`build_command` returns a `["bash", "-lc", ...]` one-liner that copies the prompt file to
`/workspace/ECHO.txt` and prints one JSON result line
`{"type":"result","cost_usd":0.0,"usage":{"input_tokens":1,"output_tokens":1}}`;
`parse_transcript` parses exactly that line into a 1-event `Trajectory`
(kind=RESULT, turns=1, usage complete).

**Definition of done.**

- `get_adapter(load_agent_config(Path("configs/agents/echo.yaml")))` returns an
  `EchoAdapter`; unknown kind raises `UnknownAgentKindError`.
- Default `context_targets` match SPEC §7 exactly for all four strategies.
- Echo's `build_command` output, run under plain `bash` in a tmpdir (no Docker), creates
  `ECHO.txt` and prints the parseable result line.

**Required tests.**

- `test_load_agent_config_and_registry`: round-trip echo.yaml → adapter instance.
- `test_unknown_kind_raises` (failure path): config with `kind: nope` →
  `UnknownAgentKindError`.
- `test_env_missing_passthrough_raises` (failure path): passthrough var not set in
  environment → `ConfigError` naming the variable, and the error message must NOT
  contain any environment values.
- `test_default_context_targets`: all four strategies.
- `test_echo_end_to_end_local`: execute build_command via subprocess bash in tmpdir;
  assert `ECHO.txt` content and `parse_transcript` yields turns==1, cost 0.0.

---

## T09: Secret redaction and transcript I/O

**Dependencies:** T02. Parallelizable with T03–T08.

**Context.** Every captured text artifact must be secret-free (SPEC §19.2) and
transcripts use the normalized JSONL schema (SPEC §10.1). The redactor combines static
API-key regexes (same patterns as `scripts/hooks/check_secrets.py` — keep them literally
in sync) with the runtime values of passthrough env vars.

**Scope.** Create `src/crunch/redact.py`, `src/crunch/trajectory.py`,
`tests/test_redact.py`, `tests/test_trajectory.py`. OUT of scope: adapter-specific
transcript parsing (lives in each adapter), cost math (T18).

**Interfaces.**

```python
# redact.py
class Redactor:
    def __init__(self, secret_values: Sequence[str] = ()) -> None
        # combines STATIC_PATTERNS (module constant: tuple[re.Pattern[str], ...])
        # with exact-string occurrences of each non-empty secret_values entry
    def redact(self, text: str) -> str          # replaces every hit with "[REDACTED]"
    def has_secrets(self, text: str) -> bool
    def redact_file(self, path: Path) -> bool   # in-place; returns True if anything changed

STATIC_PATTERNS: tuple[re.Pattern[str], ...]
# must cover at least: sk-ant-[A-Za-z0-9_-]{10,}, sk-[A-Za-z0-9_-]{20,},
# AKIA[0-9A-Z]{16}, ghp_[A-Za-z0-9]{36}, (?i)bearer\s+[A-Za-z0-9._~+/=-]{20,}

# trajectory.py
def write_transcript(events: Sequence[TranscriptEvent], path: Path, redactor: Redactor) -> None
def read_transcript(path: Path) -> tuple[TranscriptEvent, ...]   # raises CrunchError on bad lines
def count_turns(events: Sequence[TranscriptEvent]) -> int        # ASSISTANT_MESSAGE count
```

`write_transcript` redacts `content`, `tool_name`, and every string inside `raw`
(recursively) before writing; `seq` values must be dense and 1-based (re-sequenced on
write).

**Definition of done.**

- Round-trip write→read preserves events (post-redaction) exactly.
- A transcript containing an Anthropic-style key and the literal value of a fake
  passthrough secret comes back with both replaced by `[REDACTED]`.
- `read_transcript` on a file with a corrupt JSON line raises `CrunchError` naming the
  line number.

**Required tests.**

- `test_static_patterns_redacted`: one string per static pattern class, all redacted.
- `test_runtime_secret_redacted`: `Redactor(["s3cr3t-value"])` removes it from nested
  `raw` dicts too.
- `test_roundtrip`: 3 events of different kinds survive write/read.
- `test_corrupt_line_raises` (failure path): bad JSONL line → `CrunchError` with line no.
- `test_has_secrets_false_positive_free`: normal code/diff text (fixture) is untouched
  and `has_secrets` is False.

---

## T10: Context-strategy injection

**Dependencies:** T05, T07, T08. Parallelizable with T11–T13.

**Context.** Copies the strategy's artifacts from the task's `context/` dir into the
workspace at adapter-specific target paths, then commits so the injection never shows in
the final diff (SPEC §7).

**Scope.** Create `src/crunch/contextinject.py`, `tests/test_contextinject.py`. OUT of
scope: adapter-specific target tables (adapters own those), workspace creation.

**Interfaces.**

```python
def inject_context(
    task: Task, strategy: ContextStrategy, workspace: Path, adapter: AgentAdapter
) -> tuple[Path, ...]
    # returns absolute paths of created files/dirs (empty tuple for NONE).
    # raises TaskValidationError if the strategy's artifact is missing from the task
    #   (never silently degrades — SPEC §7).
    # OKF: copies okf_dir → each dir target; auto-generates the pointer AGENTS.md
    #   ("This repository ships an Open Knowledge Format bundle in ./okf/ — consult it
    #    before making changes.") at each file target.
    # after copying, calls workspace.commit_all(ws, "crunch: inject context").
```

**Definition of done.**

- For a git workspace fixture and the echo adapter: `agents_md` creates `AGENTS.md` with
  the task artifact's exact content; `skills` copies the tree recursively; `okf` creates
  `okf/` + generated pointer file; `none` creates nothing.
- After injection, `workspace.compute_diff(ws)` returns `""` (committed).
- Requesting `skills` on a task without `context/skills` raises `TaskValidationError`.

**Required tests.**

- `test_none_injects_nothing` — returns `()`, workspace unchanged.
- `test_agents_md_content_and_commit` — content matches, diff empty after.
- `test_skills_tree_copied` — nested file survives with same bytes.
- `test_okf_pointer_generated` — `okf/` exists and `AGENTS.md` mentions `okf/`.
- `test_missing_artifact_raises` (failure path): strategy without artifact →
  `TaskValidationError` naming task id and strategy.

---

## T11: Verifier runner

**Dependencies:** T05, T06. Parallelizable with T10, T12, T13.

**Context.** Runs hidden tests in a fresh container from the *task image* against a copy
of the agent's final workspace, with no network; supports partial credit and built-in
flake re-check (SPEC §9). This module never sees the agent container.

**Scope.** Create `src/crunch/verifier.py`, `tests/test_verifier.py`. OUT of scope:
choosing/​building the task image (runner passes the tag), recording results (runner).

**Interfaces.**

```python
@dataclass(frozen=True, slots=True)
class VerifierResult:
    passed: bool; score: float; flaky: bool; exit_code: int

def run_verifier(
    task: Task, workspace: Path, docker: DockerClient, task_image: str, out_dir: Path,
    *, recheck_on_fail: bool = True,
) -> VerifierResult
    # 1. copy workspace → tmp scratch (verifier must not mutate the preserved artifact)
    # 2. docker run task_image, network=None (→ --network none), mounts:
    #      scratch→/workspace rw, task.verifier dir→/verifier ro, out_dir/out→/verifier-out rw
    #    command ["bash", "/verifier/verify.sh"], timeout task.verifier.timeout_seconds
    # 3. exit 0→pass, 1→fail; other exit codes or timeout → raise VerifierError
    # 4. partial_credit → read+validate /verifier-out/score.txt ∈ [0,1]; else score = 1.0/0.0
    # 5. fail + recheck_on_fail → run once more in a NEW container from the same
    #    preserved workspace; verdict disagreement → flaky=True (final verdict = first run's)
    # logs → out_dir/r1/{stdout.log,stderr.log,result.json}, r2/ when re-checked
```

**Definition of done.**

- With a fake `DockerClient` (test double implementing the T06 interface), pass/fail/
  partial-credit/flake paths all produce correct `VerifierResult`s and on-disk logs in
  the SPEC §10.2 `verifier/` layout.
- The verifier container invocation uses the task image string it was given, network
  `None`, and mounts `/verifier` read-only (asserted on the fake's recorded call).
- `@pytest.mark.docker` end-to-end test with the example task's real `verify.sh`.

**Required tests.**

- `test_pass_and_fail_verdicts`: exit 0 → (True, 1.0), exit 1 → (False, 0.0, after
  identical re-check flaky=False).
- `test_partial_credit_score_read`: score.txt `0.7` → score 0.7.
- `test_partial_credit_missing_score` (failure path): partial_credit=True, no score.txt
  → `VerifierError`.
- `test_exit_code_2_is_infra` (failure path): exit 2 → `VerifierError`, not a fail verdict.
- `test_flake_detection`: fake returns exit 1 then exit 0 → `flaky=True`.
- `test_workspace_not_mutated`: agent workspace bytes identical before/after.
- `test_verifier_mount_readonly_and_no_network`: assert on recorded fake-docker call.

---

## T12: Example task and example wave fixture

**Dependencies:** T05. Parallelizable with T10, T11, T13.

**Context.** The public example wave (SPEC §4 `examples/waves/wave-000-example/`) gives
the walking skeleton (T14) and integration tests a real task solvable by the echo agent:
the prompt asks for a file `ECHO.txt` containing the prompt body; the hidden verifier
checks that file exists with the expected first line.

**Scope.** Create everything under `examples/waves/wave-000-example/` per SPEC §4 and §5.1
(wave.yaml, task.yaml, prompt.md, `repo.tar.gz` — a tiny git-less tree with one README —
`environment/Dockerfile` (`FROM python:3.12-slim`, plus `git` installed),
`verifier/verify.sh`, `context/AGENTS.md`), plus `tests/test_example_wave.py`. OUT of
scope: harness code changes.

**Interfaces.** `verify.sh` (exact behavior): exits 0 iff `/workspace/ECHO.txt` exists
and its first line equals `ECHO-TASK-SENTINEL`; else exits 1; never exits with any other
code. `prompt.md` first line is `ECHO-TASK-SENTINEL` (which the echo agent copies
verbatim). `task.yaml` uses the tarball repo form with a correct `tarball_sha256`,
`partial_credit: false`, limits `wall_clock_seconds: 300, max_turns: 5, budget_usd: 0.10`.

**Definition of done.**

- `crunch task validate examples/waves/wave-000-example/tasks/echo-roundtrip` exits 0.
- The tarball's sha256 in the manifest is correct (test recomputes it).
- `bash verifier/verify.sh` run locally against a workspace containing a correct
  `ECHO.txt` exits 0, against one without it exits 1 (test uses a tmpdir as
  `/workspace` substitute via env var `WORKSPACE_DIR` — verify.sh must honor
  `WORKSPACE_DIR` defaulting to `/workspace`).

**Required tests.**

- `test_example_task_validates`: `validate_task_dir` returns `[]`.
- `test_tarball_hash_correct`: recompute and compare.
- `test_verify_sh_pass_and_fail` (includes failure path): both verdicts via subprocess.

---

## T13: Wave lifecycle — create, freeze, verify-freeze

**Dependencies:** T04, T05. Parallelizable with T10–T12.

**Context.** Waves move draft→frozen→retired→disclosed; freezing hashes all wave content
into `wave.lock.json` for tamper-evidence, and runs are only allowed against frozen,
hash-verified waves (SPEC §14.1–§14.2). Wires `crunch wave create|freeze|retire`
(SPEC §16). Export is T25.

**Scope.** Create `src/crunch/wave.py`, `tests/test_wave.py`; modify `cli.py` (add
`wave` sub-app with `create`, `freeze`, `retire`). OUT of scope: `wave export` (T25),
report interactions.

**Interfaces.**

```python
def create_wave(wave_id: str, waves_dir: Path, store: ResultsStore) -> Path
    # scaffolds <waves_dir>/<wave_id>/{wave.yaml,tasks/}, inserts DB row (draft);
    # WaveStateError if dir or row already exists; validates wave_id regex (SPEC §5.1)
def compute_content_manifest(wave_dir: Path) -> list[tuple[str, str, int]]
    # sorted (posix_relpath, sha256_hex, size_bytes) over every file, excluding wave.lock.json
def freeze_wave(wave_dir: Path, pricing_file: Path, store: ResultsStore) -> str
    # validates EVERY task dir (aggregate all errors), snapshots pricing to
    # pricing.snapshot.yaml, writes wave.lock.json {"schema_version":1,"freeze_hash":...,
    # "files":[...],"frozen_at":...}, records task manifest hashes via store.upsert_task,
    # store.set_wave_status(frozen, freeze_hash=...); returns freeze_hash
def verify_freeze(wave_dir: Path) -> bool
    # recompute manifest, compare with wave.lock.json freeze_hash
```

freeze_hash = `sha256(json.dumps(manifest, separators=(",", ":"), sort_keys=False).encode())`
where manifest is the sorted list of 3-tuples rendered as lists.

**Definition of done.**

- create → freeze on a wave containing the example task yields a stable hash
  (same content twice = same hash); DB row transitions draft→frozen with the hash.
- Any byte change to any file under the wave dir (including verifier files) makes
  `verify_freeze` return False.
- Freezing a wave with an invalid task exits 3 from the CLI and lists every task's
  errors, wave stays `draft`.
- `wave retire` transitions frozen→retired; retiring a draft wave exits 2.

**Required tests.**

- `test_create_scaffold_and_db_row`.
- `test_create_duplicate_rejected` (failure path): second create → `WaveStateError`.
- `test_freeze_hash_deterministic`: two computations equal; unrelated tmp path irrelevant.
- `test_freeze_detects_tamper`: flip one byte in `verifier/verify.sh` → `verify_freeze`
  False.
- `test_freeze_invalid_task_aborts` (failure path): broken task → `TaskValidationError`,
  wave still `draft`, no `wave.lock.json` left behind.
- `test_retire_requires_frozen` (failure path).

---

## T14: Runner core and `crunch run` — WALKING SKELETON

**Dependencies:** T03, T04, T05, T06, T07, T08, T09, T10, T11, T12, T13.

**Context.** The integration milestone (SPEC §8.2 steps 1–3, 5–8; proxy step 4 arrives in
T15, limits enforcement beyond plain wall-clock in T16). After this task,
`crunch run --wave wave-000-example --task echo-roundtrip --agent echo --model echo-1
--strategy none` performs the full loop and records a `passed` row. Combined-image
building follows SPEC §6.3.

**Scope.** Create `src/crunch/runner.py`, `tests/test_runner.py`; modify `cli.py` (add
`run` command per SPEC §16). OUT of scope: retries (single attempt; any infra exception
propagates), proxy (agent container runs with network `None` for now), turn/budget
enforcement, pricing (cost = agent-reported or None), matrix.

**Interfaces.**

```python
@dataclass(frozen=True, slots=True)
class RunRequest:
    task: Task; agent_config: AgentConfig; model: str
    strategy: ContextStrategy; run_index: int; limits: RunLimits

def run_dir_for(key: RunKey, attempt: int, runs_dir: Path) -> Path
    # <runs_dir>/<wave>/<task>/<agent>__<model_slug>__<strategy>/r<run_index>a<attempt>  (SPEC §10.2)

def ensure_task_image(task: Task, docker: DockerClient) -> str
    # build from Dockerfile (tag crunch-task:<task_id>-<sha256(dockerfile bytes)[:12]>)
    # or pull pinned image ref; returns the usable tag/ref
def ensure_combined_image(task_image: str, adapter: AgentAdapter, docker: DockerClient) -> str
    # SPEC §6.3 tag scheme; skips build when image_exists

def execute_attempt(
    request: RunRequest, wave_id: str, attempt: int,
    cfg: HarnessConfig, store: ResultsStore, docker: DockerClient,
) -> RunRecord
    # SPEC §8.2: materialize → inject+commit → images → agent container (workspace rw at
    # /workspace, prompt ro at /crunch/prompt.md, wall-clock timeout) → parse+redact
    # transcript → diff+archive → verifier → meta.json/metrics.json → insert_run.
    # Container/network teardown in `finally`. verify_freeze(wave_dir) must pass first
    # unless wave_id == "wave-000-example" ... NO — DECISION: the example wave must be
    # frozen too (tests freeze it into a tmp copy); no special cases.

def execute_run(request: RunRequest, wave_id: str, cfg: HarnessConfig,
                store: ResultsStore, docker: DockerClient) -> RunRecord
    # T14: exactly one attempt (attempt = store.next_attempt(key)); T16 adds retry loop.
```

`meta.json` and `metrics.json` contents per SPEC §10.2. Status mapping in T14 (refined in
T16): verifier pass → `passed`; verifier fail → `failed`/`verifier_failed`; agent timeout
→ `failed`/`timeout`; any raised `CrunchError` propagates after teardown.

**Definition of done.**

- `@pytest.mark.docker` end-to-end: freeze a tmp copy of the example wave, run the echo
  agent, assert: DB row `passed`, run dir contains all SPEC §10.2 artifacts,
  `workspace.diff` contains `ECHO.txt`, transcript has ≥1 event, prompt is NOT present
  anywhere under the workspace (secrecy: mounted outside `/workspace`).
- Unit tests with fakes cover the orchestration order and teardown-on-error.
- `crunch run ...` exit code 0 for both pass and fail verdicts (SPEC §16).

**Required tests.**

- `test_run_dir_layout`: `run_dir_for` string matches SPEC §10.2 exactly (incl. slug).
- `test_orchestration_order`: fake docker/store record call order: materialize → inject
  → build → run agent → verifier → insert.
- `test_teardown_on_agent_error` (failure path): fake agent-run raises `DockerError`;
  container remove + network remove still called; no run row inserted (propagates).
- `test_unfrozen_wave_refused` (failure path): draft wave → `WaveStateError`.
- `test_freeze_mismatch_refused` (failure path): tampered frozen wave → `WaveStateError`.
- `test_e2e_echo_pass` (`@pytest.mark.docker`): the milestone test described above.

---

## T15: Egress proxy sidecar

**Dependencies:** T06, T14.

**Context.** Restricts agent-container egress to the agent config's `api_endpoints` using
a per-run internal Docker network plus a tinyproxy sidecar with `FilterDefaultDeny`
(SPEC §8.3). Fail-closed: the internal network has no other route out.

**Scope.** Create `src/crunch/proxy.py`, `images/proxy/Dockerfile`,
`tests/test_proxy.py`; modify `runner.py` (`execute_attempt` step 4: start proxy when
`agent_config.api_endpoints` is non-empty, else keep network `None`; pass
`HTTP_PROXY`/`HTTPS_PROXY`/`NO_PROXY=""` into the agent env; teardown in `finally`).
OUT of scope: changes to adapters or verifier (verifier stays `--network none`).

**Interfaces.**

```python
@dataclass(frozen=True, slots=True)
class ProxyHandle:
    network: str          # crunch-net-<run_id>
    container: str        # crunch-proxy-<run_id>
    proxy_url: str        # http://<proxy-ip-on-internal-net>:8888

def render_filter_file(allowed_domains: Sequence[str]) -> str
    # one anchored regex per line: ^api\.anthropic\.com$ (dots escaped); raises
    # ConfigError on domains with characters outside [A-Za-z0-9.-]
def render_tinyproxy_conf(filter_path: str) -> str
    # Port 8888, FilterDefaultDeny Yes, Filter <path>, ConnectPort 443, no upstream
def start_proxy(run_id: str, allowed_domains: Sequence[str], docker: DockerClient,
                scratch_dir: Path) -> ProxyHandle
    # create internal net; run crunch-proxy image (built once from images/proxy/Dockerfile,
    # tag "crunch-proxy:1") attached to internal net AND default bridge; mount generated
    # conf+filter ro; resolve container_ip on the internal net
def stop_proxy(handle: ProxyHandle, docker: DockerClient) -> None   # idempotent
```

`images/proxy/Dockerfile`: `FROM alpine:3.20`, `RUN apk add --no-cache tinyproxy`,
`ENTRYPOINT ["tinyproxy", "-d", "-c", "/etc/crunch/tinyproxy.conf"]`.

**Definition of done.**

- Config/filter renderers produce byte-exact expected outputs (golden tests).
- Runner integration: with fakes, assert the agent container is attached to the internal
  network and receives the three proxy env vars; teardown removes container then network.
- `@pytest.mark.docker` test: from a container on the internal net, `curl` through the
  proxy to an allowlisted domain succeeds (HTTP CONNECT established) and to a
  non-allowlisted domain is refused (403 from tinyproxy); direct egress (no proxy env)
  fails to connect at all.

**Required tests.**

- `test_filter_file_rendering`: escaping + anchoring exact.
- `test_bad_domain_rejected` (failure path): `evil domain/` → `ConfigError`.
- `test_runner_wires_proxy_env`: fake-based assertion above.
- `test_stop_proxy_idempotent`: double-stop does not raise.
- `test_egress_blocked` (`@pytest.mark.docker`): the three-way connectivity assertion.

---

## T16: Limits enforcement and failure taxonomy + retries

**Dependencies:** T14.

**Context.** Implements SPEC §8.4 (wall clock / max turns / budget) and SPEC §18
(taxonomy §18.1, retry policy §18.2, flake handling §18.3) inside the runner. Wall-clock
kill already exists from T14; this task adds turn/budget stream-watching, correct
status/failure_detail mapping, infra retries with backoff, and `needs_review` + task
flagging on verifier flake.

**Scope.** Modify `src/crunch/runner.py`; create `src/crunch/limitwatch.py`,
`tests/test_limitwatch.py`; extend `tests/test_runner.py`. OUT of scope: adapter event
formats (adapters produce `TranscriptEvent`s; the watcher consumes a generic stream),
pricing-table budget math for non-streaming agents (T18 wires `resolve_cost`; this task
only handles agent-reported streaming cost).

**Interfaces.**

```python
# limitwatch.py
class LimitWatcher:
    def __init__(self, limits: RunLimits, kill: Callable[[], None]) -> None
    def observe(self, event: TranscriptEvent) -> None
        # counts ASSISTANT_MESSAGE turns; tracks cumulative cost from raw events that
        # carry {"cost_usd": float} or usage totals; calls kill() at most once when a
        # limit is breached and records which
    @property
    def breached(self) -> FailureDetail | None    # TURN_LIMIT | BUDGET_EXCEEDED | None

# runner.py additions
def classify_failure(agent_exit: DockerRunResult, trajectory_parseable: bool,
                     stderr_tail: str) -> tuple[RunStatus, FailureDetail | None]
    # SPEC §18.1 disambiguation: timeout → (FAILED, TIMEOUT); nonzero exit with
    # parseable transcript → (FAILED, AGENT_CRASH); nonzero without → (INFRA_ERROR,
    # AGENT_CRASH); stderr matching API-error patterns (r"HTTP/?\s*5\d\d",
    # r"(?i)rate.?limit", r"(?i)connection (reset|refused)") → (INFRA_ERROR, API_ERROR)

def execute_run(...) -> RunRecord   # now loops: for attempt in 1..1+max_infra_retries,
    # sleeping backoff_seconds * 2**(attempt-1) between attempts; every attempt's record
    # is inserted (append-only); returns the final record; raises nothing on
    # exhausted retries (final record stays infra_error; CLI maps to exit 4)
```

Verifier-pass-wins rule (SPEC §8.4): if the verifier passes, status is `passed` even
when a limit was breached. Flake: `VerifierResult.flaky` → status `needs_review`,
detail `verifier_flake`, `store.flag_task(...)` with a reason naming the run_id.

**Definition of done.**

- All taxonomy rows of SPEC §18.1 are reachable in unit tests via fakes and produce the
  exact (status, failure_detail) pairs.
- Turn limit: a fake event stream with `max_turns=3` kills after the 3rd
  assistant message and records `failed`/`turn_limit` (unless verifier passes).
- Budget: cumulative streamed cost crossing `budget_usd` kills and records
  `budget_exceeded`.
- Retry loop: fake raising `DockerError` twice then succeeding yields three rows
  (attempts 1, 2 = `infra_error`; 3 = terminal), with backoff sleeps 30 then 60 (clock
  faked — real `time.sleep` is forbidden in library code by guardrails; inject a
  `sleep: Callable[[float], None]` parameter defaulting to `time.sleep` is NOT allowed
  either — **DECISION:** `execute_run` takes `sleep: Callable[[float], None]` injected
  from `cli.py`, keeping `time.sleep` in the CLI module only).

**Required tests.**

- `test_classify_failure_matrix`: parametrized over all SPEC §18.1 rows.
- `test_turn_limit_kills`: kill callback invoked exactly once, breached == TURN_LIMIT.
- `test_budget_limit_kills`.
- `test_verifier_pass_wins_over_timeout`: timeout + verifier pass → `passed`.
- `test_retry_records_all_attempts` (failure path): the 3-row scenario incl. backoff
  values captured from the injected sleep.
- `test_exhausted_retries_returns_infra_error` (failure path): final record
  `infra_error`, no exception.
- `test_flake_flags_task`: flaky verifier result → `needs_review` row + `flag_task` call.

---

## T17: Pricing table and cost computation

**Dependencies:** T02, T09. Parallelizable with T15, T16.

**Context.** Loads `configs/pricing.yaml` (SPEC §11) and computes USD cost from
`TokenUsage` when the agent doesn't self-report; resolution order agent-reported →
pricing table.

**Scope.** Create `src/crunch/pricing.py`, `configs/pricing.yaml` (entries for:
`claude-sonnet-4-6`, `claude-opus-4-8`, `gpt-5.3-codex`, `deepseek/deepseek-v3.2`,
`zhipu/glm-5`, `moonshot/kimi-k2.5`, `qwen/qwen3-coder-plus`, `echo-1` at all-zero
prices), `tests/test_pricing.py`; modify `runner.py` to call `resolve_cost` and store
`cost_usd`/`cost_source`. OUT of scope: budget enforcement (T16), report math.

**Interfaces.**

```python
@dataclass(frozen=True, slots=True)
class ModelPricing:
    input_per_mtok: float; output_per_mtok: float
    cache_read_per_mtok: float; cache_write_per_mtok: float

def load_pricing(path: Path) -> Mapping[str, ModelPricing]
    # raises ConfigError: bad schema_version, negative price, non-mapping entry
def compute_cost(usage: TokenUsage, pricing: ModelPricing) -> float
    # sum(tokens * per_mtok / 1_000_000), plain float math, round(_, 6)
def resolve_cost(trajectory: Trajectory, model: str,
                 table: Mapping[str, ModelPricing]) -> tuple[float, str]
    # reported_cost_usd is not None → (it, "agent")
    # else model in table → (compute_cost(...), "pricing_table")
    # else → raise ConfigError (matrix pre-validates, so reaching this is a bug — fail loud)
```

**Definition of done.**

- `compute_cost` on 1M input + 1M output tokens equals `input_per_mtok +
  output_per_mtok` exactly.
- Runner records `cost_source="agent"` for echo (reports 0.0) and `"pricing_table"`
  when `reported_cost_usd` is None.

**Required tests.**

- `test_compute_cost_arithmetic`: hand-computed case with all four token kinds.
- `test_resolve_prefers_agent_reported`.
- `test_resolve_falls_back_to_table`.
- `test_unknown_model_raises` (failure path): `ConfigError` naming the model.
- `test_negative_price_rejected` (failure path): loader `ConfigError`.

---

## T18: Claude Code adapter

**Dependencies:** T08, T09. Parallelizable with T19, T20.

**Context.** Wraps the Claude Code CLI per SPEC §6.4: non-interactive `claude -p` with
`--output-format stream-json`, native `--max-turns`, model flag, permission bypass
(container is the sandbox). Parses stream-json events into the normalized transcript
(SPEC §10.1) including usage and reported cost from the terminal `result` event.

**Scope.** Create `src/crunch/agents/claude_code.py`, `configs/agents/claude-code.yaml`
(SPEC §17.1 verbatim), `tests/test_agent_claude_code.py`,
`tests/fixtures/transcripts/claude_code_stream.jsonl` (a hand-written but
format-faithful sample: system init, two assistant messages with a tool_use block, a
tool_result, final result event with `usage` and `total_cost_usd`). OUT of scope:
running the real CLI (no network in tests), runner changes.

**Interfaces.** Class `ClaudeCodeAdapter(AgentAdapter)`, `kind = "claude_code"`,
registered in `registry.ADAPTERS`.

- `install_script()`: `npm install -g @anthropic-ai/claude-code@<extra["cli_version"]>`
  preceded by installing Node 22 (apt-based on debian images; the script must check
  `command -v npm` first and install nodejs if missing).
- `build_command(prompt_path, model, limits)` →
  `["bash", "-lc", 'claude -p "$(cat <prompt_path>)" --output-format stream-json
  --verbose --max-turns <limits.max_turns> --model <model> <extra["permission_flag"]>']`.
- `parse_transcript(stdout_path)`: maps stream-json types → `EventKind`
  (`system`→SYSTEM, `assistant`→ASSISTANT_MESSAGE, content blocks of type `tool_use`→
  additional TOOL_CALL events with `tool_name`, `user` with `tool_result` blocks→
  TOOL_RESULT, `result`→RESULT); fills `TokenUsage` from the result event's `usage`
  (`complete=True` when all four fields present), `reported_cost_usd` from
  `total_cost_usd`. Unparseable lines are skipped but counted; >20% skipped →
  `AgentInvocationError`.
- `context_targets`: SPEC §7 claude_code column (`AGENTS.md`+`CLAUDE.md`,
  `.claude/skills/`, okf + both pointer files).

**Definition of done.**

- Fixture parses into the exact expected event sequence (golden assertion on kinds,
  tool names, seq density) with correct usage numbers and cost.
- `build_command` output contains the pinned flags and honors `extra` overrides.
- Config round-trips through `load_agent_config` and the registry.

**Required tests.**

- `test_parse_fixture_events_and_usage`: golden.
- `test_build_command_flags`: max-turns/model/permission flag present; prompt path
  referenced, prompt CONTENT not embedded (comes from the file at runtime).
- `test_mostly_garbage_stdout_raises` (failure path): fixture of 10 lines, 8 corrupt →
  `AgentInvocationError`.
- `test_context_targets_claude`: all four strategies match SPEC §7.
- `test_missing_cli_version_extra` (failure path): config without
  `extra.cli_version` → `ConfigError` at adapter construction.

---

## T19: Codex CLI adapter

**Dependencies:** T08, T09. Parallelizable with T18, T20.

**Context.** Wraps Codex CLI non-interactive mode (`codex exec --json`) per SPEC §6.4.
Codex has no native turn cap → the adapter declares it, and the runner's `LimitWatcher`
(T16) enforces turns externally; sandbox is disabled because the container provides it.

**Scope.** Create `src/crunch/agents/codex_cli.py`, `configs/agents/codex-cli.yaml`,
`tests/test_agent_codex_cli.py`, `tests/fixtures/transcripts/codex_exec.jsonl`
(format-faithful sample of codex `--json` event lines incl. a `token_count`/usage event).
OUT of scope: real CLI execution, runner changes.

**Interfaces.** `CodexCliAdapter(AgentAdapter)`, `kind = "codex_cli"`.

- `install_script()`: `npm install -g @openai/codex@<extra["cli_version"]>` (+ node
  bootstrap as in T18).
- `build_command` → `["bash", "-lc", 'codex exec --model <model> --json
  --skip-git-repo-check --sandbox danger-full-access -- "$(cat <prompt_path>)"']`.
- `parse_transcript`: maps codex JSON events (agent message / command execution /
  turn events / final usage) into `EventKind`s; usage from the last usage-bearing event;
  `reported_cost_usd = None` (Codex does not report USD — pricing table takes over,
  SPEC §11). Same >20%-garbage rule as T18.
- Config `env_passthrough: [OPENAI_API_KEY]`,
  `api_endpoints: [api.openai.com, chatgpt.com]`.

**Definition of done / Required tests.** Mirror T18 one-for-one against the codex fixture
(golden parse incl. `reported_cost_usd is None`; build_command flags; garbage-stdout
failure path; default `context_targets` per SPEC §7 codex column; missing cli_version
failure path).

---

## T20: opencode adapter (OpenAI-compatible / open-weight models)

**Dependencies:** T08, T09. Parallelizable with T18, T19.

**Context.** Covers open-weight models via OpenRouter/Fireworks using opencode's
non-interactive `opencode run` (SPEC §6.4). Model strings are provider-prefixed
(`openrouter/deepseek/deepseek-v3.2`). opencode does not stream cost → pricing table.

**Scope.** Create `src/crunch/agents/opencode.py`, `configs/agents/opencode.yaml`,
`tests/test_agent_opencode.py`, `tests/fixtures/transcripts/opencode_run.log`. OUT of
scope: real CLI execution, provider auth flows beyond env passthrough
(`OPENROUTER_API_KEY`, `FIREWORKS_API_KEY`).

**Interfaces.** `OpencodeAdapter(AgentAdapter)`, `kind = "opencode"`.

- `install_script()`: `curl -fsSL https://opencode.ai/install | bash` pinned via
  `VERSION=<extra["cli_version"]>` env (per opencode's installer contract).
- `build_command` → `["bash", "-lc", 'opencode run --model <extra["provider"]>/<model>
  --print-logs "$(cat <prompt_path>)"']`.
- `parse_transcript`: parses the structured log lines opencode emits (tool invocations,
  assistant text, token totals when present); when token totals are absent, returns
  `TokenUsage(0,0,0,0, complete=False)` — the run then reports cost via pricing table
  with `usage_complete=false` recorded in meta (SPEC §10.1).
- `api_endpoints: [openrouter.ai, api.fireworks.ai]`.

**Definition of done / Required tests.** Mirror T18: golden parse of the fixture;
`test_usage_incomplete_marked` (fixture without token totals → `complete=False`);
build_command includes provider prefix; garbage-input failure path
(`AgentInvocationError`); missing `extra.provider` → `ConfigError` (failure path).

---

## T21: Matrix expansion and sequential executor

**Dependencies:** T13, T14, T16, T17.

**Context.** Turns a matrix YAML (SPEC §17.3) into an ordered list of cells × repeats,
pre-validates everything (frozen wave, agent/model/pricing/strategy availability, limit
overrides only lower), executes sequentially with resume, never lets one run abort the
matrix (SPEC §13). Wires `crunch matrix run` (SPEC §16).

**Scope.** Create `src/crunch/matrix.py`, `configs/matrix.example.yaml` (SPEC §17.3
verbatim), `tests/test_matrix.py`; modify `cli.py`. OUT of scope: parallelism (non-goal),
report generation.

**Interfaces.**

```python
@dataclass(frozen=True, slots=True)
class MatrixSpec:
    wave: str; tasks: tuple[str, ...] | None       # None = "all"
    agents: tuple[tuple[str, str], ...]            # (agent_name, model)
    strategies: tuple[ContextStrategy, ...]
    runs_per_cell: int
    limit_overrides: Mapping[str, float] | None

@dataclass(frozen=True, slots=True)
class MatrixCell:
    task_id: str; agent: str; model: str
    strategy: ContextStrategy; run_index: int

def load_matrix(path: Path) -> MatrixSpec                       # ConfigError on schema issues
def expand_matrix(spec: MatrixSpec, wave_dir: Path,
                  agent_configs: Mapping[str, AgentConfig],
                  pricing: Mapping[str, ModelPricing]) -> list[MatrixCell]
    # deterministic order: sorted by (task_id, agent, model, strategy, run_index);
    # raises ConfigError/TaskValidationError per SPEC §13 validation list
def effective_limits(task: Task, overrides: Mapping[str, float] | None) -> RunLimits
    # overrides may only LOWER; raising any value → ConfigError

@dataclass(frozen=True, slots=True)
class MatrixSummary:
    total: int; executed: int; skipped: int; passed: int; failed: int; infra_error: int

def run_matrix(spec: MatrixSpec, cfg: HarnessConfig, store: ResultsStore,
               docker: DockerClient, *, resume: bool, dry_run: bool,
               sleep: Callable[[float], None]) -> MatrixSummary
    # resume: skip cells where store.has_valid_run(key) at current harness_version;
    # dry_run: expand+validate only, executed == 0; per-cell CrunchError from
    # execute_run is caught, counted as infra_error, and execution continues.
```

**Definition of done.**

- Expansion of the SPEC §17.3 example over a 2-task wave yields exactly
  2 × 3 × 3 × 5 = 90 cells in deterministic sorted order.
- Every SPEC §13 validation failure mode raises before any run executes.
- `--dry-run` prints the plan (via cli) and touches neither Docker nor the store.
- Resume skips completed cells and re-runs `infra_error`-only cells.

**Required tests.**

- `test_expand_deterministic_and_complete`: count + order stable across two calls.
- `test_unfrozen_wave_rejected` (failure path).
- `test_model_not_in_agent_config_rejected` (failure path).
- `test_strategy_missing_artifact_rejected` (failure path, uses a task without
  `context/skills`).
- `test_override_cannot_raise_limit` (failure path): `budget_usd: 99` over a task cap of
  5 → `ConfigError`.
- `test_resume_skips_valid_runs`: fake store; only missing cells executed.
- `test_one_run_crash_does_not_abort` (failure path): fake `execute_run` raising for one
  cell; summary shows it as infra_error and later cells still executed.

---

## T22: Report aggregation and Markdown tables

**Dependencies:** T04. Parallelizable with T18–T21.

**Context.** Pure read-side aggregation over `store.counted_runs` implementing the
normative metric definitions of SPEC §15, rendered as publication-ready Markdown. Charts
are T23. Wires `crunch report` (Markdown part) per SPEC §16.

**Scope.** Create `src/crunch/report/tables.py`, `tests/test_report_tables.py`; modify
`cli.py` (add `report` command writing `report.md`; chart calls added in T23). OUT of
scope: matplotlib, statistical tests beyond Wilson interval + variance.

**Interfaces.**

```python
@dataclass(frozen=True, slots=True)
class CellAggregate:
    wave_id: str; agent: str; model: str; strategy: ContextStrategy
    n: int; passed: int; failed: int
    pass_rate: float                    # passed / (passed + failed)
    pass_ci_low: float; pass_ci_high: float   # Wilson 95%
    mean_score: float | None
    mean_cost_usd: float | None
    cost_per_resolved_usd: float | None # sum(cost)/passed; None when passed == 0 (render "∞")
    mean_tokens_in: float | None; mean_tokens_out: float | None
    pass_variance: float                # sample variance of the 0/1 pass outcomes

def wilson_interval(passes: int, n: int) -> tuple[float, float]   # (0.0, 1.0) when n == 0
def aggregate(records: Sequence[RunRecord]) -> list[CellAggregate]
    # groups by (wave_id, agent, model, strategy); input records are counted_runs output
def per_task_rows(records: Sequence[RunRecord]) -> list[tuple[str, str, str, str, str, int, int]]
    # (wave, task, agent, model, strategy, passed, n)
def render_markdown(aggregates: Sequence[CellAggregate],
                    per_task: Sequence[tuple[str, str, str, str, str, int, int]],
                    hygiene: Mapping[str, int]) -> str
    # hygiene keys: "infra_error_runs", "needs_review_runs", "flagged_tasks"
```

**Definition of done.**

- Metric math matches SPEC §15 definitions on hand-computed fixtures (e.g. 3 passed +
  2 failed, known costs → pass_rate 0.6, exact cost_per_resolved).
- Markdown contains the summary table with the exact SPEC §15 column set, a per-task
  table, and the data-hygiene appendix; renders "∞" for zero-pass cells.
- `crunch report --out DIR` with filters writes `report.md`; zero-match filter exits 2.

**Required tests.**

- `test_aggregate_hand_computed`: exact pass_rate, cost_per_resolved, variance.
- `test_wilson_interval_known_values`: (5, 10) case vs. published value ±1e-3; (0, 0) →
  (0.0, 1.0).
- `test_zero_pass_cost_is_none_rendered_infinity`.
- `test_excluded_rows_never_reach_aggregate` (failure path): passing a record with
  status `infra_error` into `aggregate` raises `ValueError` (defensive: aggregation
  trusts `counted_runs`, so a violation is a bug upstream — fail loud).
- `test_cli_zero_match_exit_2` (failure path).

---

## T23: Report charts

**Dependencies:** T22.

**Context.** Renders the four chart families of SPEC §15 from `CellAggregate`s as both
PNG (300 dpi) and SVG using matplotlib's Agg backend (no display server).

**Scope.** Create `src/crunch/report/charts.py`, `tests/test_report_charts.py`; modify
`cli.py` (report command now also writes charts). OUT of scope: table logic, new metrics.

**Interfaces.**

```python
def render_all_charts(aggregates: Sequence[CellAggregate], out_dir: Path) -> list[Path]
    # writes pass_rate.{png,svg}, cost_per_resolved.{png,svg}, tokens.{png,svg},
    # variance.{png,svg}; returns the 8 paths; raises ValueError on empty aggregates
def render_pass_rate(aggregates: ..., out_dir: Path) -> list[Path]      # grouped bars per
def render_cost_per_resolved(...) -> list[Path]  # zero-pass cells annotated "∞", bar at axis max
def render_tokens(...) -> list[Path]             # stacked in/out
def render_variance(...) -> list[Path]           # pass rate with Wilson error bars
```

`matplotlib.use("agg")` must be set before any pyplot import (module-level in charts.py).
Figures must be closed (`plt.close(fig)`) after saving — no leaked figures.

**Definition of done.**

- On a 2-agent × 2-strategy fixture, all 8 files exist, PNGs are non-empty and start
  with the PNG magic bytes, SVGs contain `<svg`.
- Labels include agent+model+strategy; no chart requires a display server (tests run
  headless).

**Required tests.**

- `test_all_charts_written`: 8 files, magic-byte checks.
- `test_empty_aggregates_raises` (failure path): `ValueError`.
- `test_infinity_annotation_present`: zero-pass fixture → SVG text contains `∞`.
- `test_no_figure_leak`: `plt.get_fignums() == []` after rendering.

---

## T24: Wave retire integration + disclosure export

**Dependencies:** T13, T14. Parallelizable with T22, T23.

**Context.** Builds the public disclosure bundle for a retired wave: full task content
including verifiers, every run's artifacts, results CSV, pricing snapshot, freeze-hash
verification — with a final redaction sweep that hard-fails on any residual secret
(SPEC §14.3). Wires `crunch wave export`.

**Scope.** Create `src/crunch/export.py`, `tests/test_export.py`; modify `cli.py`. OUT of
scope: wave retire itself (T13), any upload/publish mechanics (out of harness scope).

**Interfaces.**

```python
def export_wave(wave_id: str, cfg: HarnessConfig, store: ResultsStore, out_dir: Path) -> Path
    # returns export/<wave_id>/ root. Steps (SPEC §14.3):
    # 1. store.get_wave_status must be RETIRED or DISCLOSED, else WaveStateError
    # 2. verify_freeze(wave_dir) must pass, else WaveStateError (exit 3 at CLI)
    # 3. copy wave dir (tasks incl. verifier/, context/), wave.lock.json,
    #    pricing.snapshot.yaml
    # 4. copy every run dir under runs_dir/<wave_id>/
    # 5. dump all wave run rows to results.csv (all runs-table columns, header row)
    # 6. redaction sweep: Redactor().has_secrets over every text file (<= 10 MiB,
    #    UTF-8-decodable) in the bundle; any hit → SecretLeakError (add to errors.py,
    #    subclass CrunchError; CLI exit 1) and the partial bundle is DELETED
    # 7. write EXPORT.json {"harness_version","exported_at","freeze_hash_verified": true}
    # 8. store.set_wave_status(wave_id, DISCLOSED)
```

**Definition of done.**

- Exporting a retired fixture wave (with two fake run dirs and seeded DB rows) produces
  the full SPEC §14.3 layout; results.csv row count matches DB.
- A planted fake API key in a run log aborts the export, deletes the partial bundle,
  and exits 1.
- Export of a frozen (not retired) wave exits 2 at the CLI (`WaveStateError`).

**Required tests.**

- `test_export_layout_complete`: every SPEC §14.3 entry present.
- `test_results_csv_matches_store`.
- `test_secret_aborts_and_cleans` (failure path): planted `sk-ant-...` key → raise +
  no bundle dir left.
- `test_requires_retired_status` (failure path).
- `test_tampered_wave_refused` (failure path): flip a byte post-freeze → `WaveStateError`.
- `test_marks_disclosed`: wave status after export.

---

## T25: `crunch doctor` and `crunch task flag`

**Dependencies:** T03, T04, T08, T17. Parallelizable with T22–T24.

**Context.** Preflight diagnostics (SPEC §16): docker reachable, paths exist/writable,
DB opens, every agent's passthrough env vars set, pricing covers every configured agent
model. Plus the manual task-flag command feeding the report hygiene appendix.

**Scope.** Create `src/crunch/doctor.py`, `tests/test_doctor.py`; modify `cli.py` (add
`doctor`, `task flag`). OUT of scope: fixing problems automatically.

**Interfaces.**

```python
@dataclass(frozen=True, slots=True)
class DoctorCheck:
    name: str; ok: bool; detail: str    # detail NEVER contains env var values

def run_doctor(cfg: HarnessConfig, docker: DockerClient) -> list[DoctorCheck]
    # checks, in order: docker_version, paths_writable (each of the five path keys),
    # db_openable, agent_env:<name> per agent config, pricing:<agent>/<model> per pair
```

CLI prints one line per check (`ok`/`FAIL` + name + detail) and exits 5 if any failed,
0 otherwise. `task flag WAVE TASK --reason TEXT` calls `store.flag_task` and exits 0;
missing task row exits 2.

**Definition of done.**

- With everything healthy (fake docker + tmp paths + env vars set), doctor exits 0.
- Each individual failure mode flips exactly its own check and the exit code to 5.
- Doctor output never contains the value of any env var (only names).

**Required tests.**

- `test_all_green_exit_0`.
- `test_missing_env_var_detected` (failure path): unset key → that check fails, others
  unaffected, value absent from output.
- `test_unreachable_docker_detected` (failure path).
- `test_pricing_gap_detected` (failure path): agent model missing from pricing.
- `test_flag_task_cli`: flag then `store.flagged_tasks` shows it; unknown task exits 2.

---

## T26: End-to-end hardening pass and README

**Dependencies:** all previous tasks.

**Context.** Final integration: a full `@pytest.mark.docker` matrix run over the example
wave with the echo agent (2 strategies × 2 repeats), then report + export, asserting the
complete artifact chain. Also the user-facing README quickstart. This task adds NO new
features — only tests, README, and fixes for integration bugs it uncovers.

**Scope.** Create `tests/test_e2e.py`, rewrite `README.md` (install via uv, docker
requirements, 10-line quickstart: db init → wave create/freeze → run → report). Modify
other files only to fix bugs found (each fix in its own `fix(T26):` commit). OUT of
scope: new functionality, new config surface.

**Interfaces.** None new (that's the point).

**Definition of done.**

- `uv run pytest -m docker tests/test_e2e.py` passes on a machine with Docker: matrix of
  echo × {none, agents_md} × 2 repeats → 4 `passed` rows; `crunch report` writes
  report.md + 8 chart files; retire + export produces a clean bundle.
- `uv run pytest` (non-docker) full suite passes with coverage ≥ 80% (the guardrail
  threshold).
- README quickstart commands are copy-paste runnable.

**Required tests.**

- `test_e2e_matrix_report_export` (`@pytest.mark.docker`): the chain above with
  assertions at each stage (row counts, file existence, export completeness).
- `test_e2e_resume_after_interrupt` (`@pytest.mark.docker`, failure path): run matrix,
  delete one run's DB rows... rows are append-only — instead: run matrix with
  `runs_per_cell: 2` twice with `--resume`; second invocation executes 0 runs
  (summary.skipped == total).
- `test_readme_commands_exist`: every `crunch ...` command mentioned in README parses
  under the typer app (`CliRunner` with `--help`).
