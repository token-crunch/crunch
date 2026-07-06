# S09 — Cap the exponential infra-retry backoff

**Source:** IMPROVEMENTS.md #9 — **corrected against current code**. **Size:** S.
**Merge order:** independent of everything; merge any time.

## Context (current behavior — differs from IMPROVEMENTS.md)

IMPROVEMENTS.md #9 claims the retry delay is fixed. It is not: `execute_run`
(`src/crunch/runner.py:66-98`) already sleeps exponentially between infra-error
attempts:

```python
if retry_index < max_attempts - 1:
    sleep(cfg.backoff_seconds * (2**retry_index))       # runner.py:93-94
```

with `backoff_seconds` (default 30) and `max_infra_retries` (default 2) parsed in
`src/crunch/config.py:79-82` (`_parse_retry`, `_RETRY_KEYS` at `config.py:17`,
`HarnessConfig` fields at `config.py:34-35`). SPEC §18 documents the schedule as
`backoff_seconds * 2^(attempt-1)` (`SPEC.md:903`), and `crunch.toml.example:19`
comments "base for exponential backoff: 30, 60".

What is actually missing is a **ceiling**: with a larger `max_infra_retries` (a user
raising it to ride out a long Docker/API outage), delays grow unboundedly
(30, 60, 120, 240, 480, …). The remaining work is a capped schedule:
`min(backoff_seconds * 2**retry_index, max_backoff_seconds)`.

## Binding interface

`src/crunch/config.py`:

```python
_RETRY_KEYS = frozenset({"max_infra_retries", "backoff_seconds", "max_backoff_seconds"})

@dataclass(frozen=True, slots=True)
class HarnessConfig:
    ...existing fields unchanged, then append:
    max_backoff_seconds: int = 300
```

- Appending the field **with a default** keeps every existing direct construction of
  `HarnessConfig` working (tests build it positionally/by keyword in
  `tests/test_proxy.py:214`, `tests/test_export.py:41`, `tests/test_runner.py:195`,
  `tests/test_matrix.py:60` — none may need edits; verify).
- `_parse_retry` returns a third value: `int(table.get("max_backoff_seconds", 300))`.
- Validation in `load_config` (or `_parse_retry`): raise
  `ConfigError("max_backoff_seconds must be >= backoff_seconds")` when violated, and
  `ConfigError` for non-positive values of either (match the existing error style,
  plain message strings).

`src/crunch/runner.py:94` becomes:

```python
sleep(min(cfg.backoff_seconds * (2**retry_index), cfg.max_backoff_seconds))
```

## Tasks

1. Config changes per the binding interface (`_RETRY_KEYS`, `_parse_retry` return
   shape and call site at `config.py:109`, new `HarnessConfig` field, validation,
   `load_config` constructor call at `config.py:112-126`).
2. Runner change per the binding interface (one line).
3. Docs:
   - `crunch.toml.example` `[retry]` section: add
     `max_backoff_seconds = 300  # ceiling for the exponential backoff` and keep the
     existing comment style.
   - SPEC §17.4 config example (`SPEC.md:874` region): add the key.
   - SPEC §18 (`SPEC.md:903`): schedule becomes
     `min(backoff_seconds * 2^(attempt-1), max_backoff_seconds)`.

## Tests

`tests/test_config.py` (follow existing test style there — `tests/test_config.py:69`
already asserts the default `backoff_seconds`):

1. `test_max_backoff_default` — config without the key → `max_backoff_seconds == 300`.
2. `test_max_backoff_custom` — key set to 120 → parsed.
3. `test_max_backoff_below_base_rejected` — `backoff_seconds = 30`,
   `max_backoff_seconds = 10` → `ConfigError`.
4. Unknown-key rejection still works (`[retry] bogus = 1` → `ConfigError`) — extend
   only if not already covered.

`tests/test_runner.py` (there is an existing retry test using a recording fake
`sleep`; extend the pattern):

5. `test_backoff_capped` — `HarnessConfig` with `backoff_seconds=30`,
   `max_backoff_seconds=100`, `max_infra_retries=4`; force every attempt to
   infra-error (existing fixtures/monkeypatching in `tests/test_runner.py` show how);
   assert recorded sleeps are `[30, 60, 100, 100]`.
6. `test_backoff_uncapped_below_ceiling` — defaults (`max_infra_retries=2`): sleeps
   `[30, 60]` — pins that behavior is unchanged for default configs.

## Acceptance

```
uv run pre-commit run --all-files --hook-stage pre-commit
uv run basedpyright
uv run pytest -m "not docker" -q --cov=src/crunch --cov-fail-under=80
```

All existing tests pass **unmodified** (defaulted field, unchanged default schedule).

## Out of scope

- Jitter/randomization (runs must stay reproducible), per-error-class backoff
  policies, renaming `backoff_seconds`, retry-budget changes, and updating
  IMPROVEMENTS.md itself.
