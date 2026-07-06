# S06 — Collapse per-command CLI boilerplate

**Source:** IMPROVEMENTS.md #6. **Size:** M.
**Merge order:** LAST of all specs touching `cli.py` (S01, S05, S07, S08). It rewrites
the shared boilerplate in every command, so it rebases over the others trivially while
the reverse produces conflicts in every command body.

## Context (current behavior)

Almost every command in `src/crunch/cli.py` repeats the same preamble:

```python
cfg = load_config(config or _default_config_path())
with ResultsStore(cfg.db_path) as store:
    store.init_schema()
    ...
```

Occurrences: `db_init` (`cli.py:68-70`), `task_flag` (`cli.py:94-96`),
`wave_create` (`cli.py:132-135`), `wave_freeze` (`cli.py:152-156`),
`run_command` (`cli.py:278`, `cli.py:292-293`), `report_command`
(`cli.py:398`, `cli.py:403-404`), `wave_export` (`cli.py:447-450`),
`wave_retire` (`cli.py:472-475`), `_execute_matrix_cli` (`cli.py:189-191`).
Two commands load config **without** opening a store: `doctor_command`
(`cli.py:111`) and the pre-execution half of `matrix_run` (`cli.py:230`).

Each also declares the identical `--config` option:

```python
config: Annotated[Path | None, typer.Option("--config", help="Path to crunch.toml.")] = None,
```

Repetition means `--config` handling and `init_schema()` policy can drift per command.

## Goal

One helper that yields a loaded config + initialized store; one shared `--config`
option declaration. Command bodies shrink to their actual logic. No behavior change:
identical exit codes, identical stdout/stderr for every command.

## Binding interface

In `src/crunch/cli.py` (all private to the module):

```python
_ConfigOption = Annotated[
    Path | None,
    typer.Option("--config", help="Path to crunch.toml."),
]

def _load_cfg(config: Path | None) -> HarnessConfig:
    return load_config(config or _default_config_path())

@contextmanager
def _open_store(config: Path | None) -> Iterator[tuple[HarnessConfig, ResultsStore]]:
    """Load config, open the results store, run init_schema, yield both."""
```

- `_open_store` composes `_load_cfg` + `ResultsStore(cfg.db_path)` (context-managed)
  + `store.init_schema()`, yielding `(cfg, store)`.
- Commands that need config only (`doctor_command`, the validation half of
  `matrix_run`) use `_load_cfg`.
- Every command's `config` parameter becomes `config: _ConfigOption = None`. Typer
  resolves `Annotated` aliases fine; verify `--help` output is unchanged.

## Tasks

1. Add `_ConfigOption`, `_load_cfg`, `_open_store` near `_default_config_path`
   (`cli.py:55-57`).
2. Rewrite each command listed above to use them. Care points:
   - **Exception mapping stays per-command.** e.g. `wave_create` maps
     `WaveStateError` → exit 2 (`cli.py:137-139`) while `run_command` maps it → exit 3
     (`cli.py:305-307`). `_open_store` must NOT catch anything. Where a `try:`
     currently wraps the `with ResultsStore(...)` block (e.g. `wave_create`,
     `wave_freeze`, `wave_export`, `wave_retire`, `_execute_matrix_cli`), the `try:`
     now wraps `with _open_store(config) as (cfg, store):`. `ConfigError` from
     `load_config` inside `_open_store` will now be caught by those commands'
     `except CrunchError`/`ConfigError` handlers where before it escaped — check each
     command: **preserve today's behavior**, i.e. if today a bad config file raises an
     uncaught `ConfigError` out of a command (traceback, exit 1), keep the
     `_load_cfg` call *outside* the `try:` in that command. Audit every command
     individually against current `main` and pin with tests (task 4).
   - `run_command` loads agent config and task before opening the store
     (`cli.py:279-291`); keep that order — `_load_cfg` first, `_open_store` may
     re-load config (cheap, deterministic) or take an optional pre-loaded
     `cfg: HarnessConfig | None = None` parameter; choose the parameter to avoid
     double parsing: `_open_store(config, cfg=cfg)`.
   - `matrix_run` (`cli.py:213-255`): validation phase uses `_load_cfg`; execution
     continues to go through `_execute_matrix_cli`, which switches to `_open_store`.
3. Delete now-unused direct imports if any become unreferenced (unlikely;
   `load_config`, `ResultsStore` are still used by the helpers).
4. Regression-pin behavior in `tests/test_cli.py` **before** refactoring (add missing
   ones, keep existing):
   - `test_missing_config_exit_codes` — for each of `db init`, `task flag`,
     `wave create`, `wave freeze`, `wave retire`, `wave export`, `report`,
     `matrix run`, `run`, `doctor`: invoking with `--config /nonexistent/crunch.toml`
     produces exactly the same exit code and stderr as on current `main`. Record the
     current behavior first (run the suite on `main`); encode those observed values in
     the test table. This is the contract that the refactor must not shift.
   - `test_config_env_fallback` — `CRUNCH_CONFIG` env var still respected
     (`_default_config_path`, `cli.py:55-57`) for at least one command.
5. Confirm `--help` for each command still lists `--config` with the same help text.

## Tests

Beyond task 4's pins: no new behavior, so no new behavior tests. Coverage of the
helpers comes from the existing command tests exercising them.

## Acceptance

```
uv run pre-commit run --all-files --hook-stage pre-commit
uv run basedpyright
uv run pytest -m "not docker" -q --cov=src/crunch --cov-fail-under=80
```

Plus: `grep -c "load_config(config or _default_config_path())" src/crunch/cli.py`
returns 0 (all call sites through `_load_cfg`), and every existing CLI test passes
unmodified.

## Out of scope

- Changing any exit code, message, or `--config` semantics.
- Moving helpers out of `cli.py` (library modules must not import typer).
- The hygiene/report internals (S05), report formats (S07), matrix options (S01/S08).
