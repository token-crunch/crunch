# crunch

Agentic-coding benchmark harness. See [SPEC.md](SPEC.md) for the full design.

## Requirements

- Python 3.12 ([uv](https://docs.astral.sh/uv/))
- Docker (CLI on `PATH`, daemon running) for real agent runs

## Setup

```bash
uv sync --all-groups
uv run pre-commit install --hook-type pre-commit --hook-type commit-msg
cp crunch.toml.example crunch.toml
```

Edit `crunch.toml` `[paths]` if you want data outside the default `~/crunch-data` layout.

## Quickstart

From the repo root, using paths under `./.crunch` (create the dirs once):

```bash
mkdir -p .crunch/waves .crunch/runs .crunch/git-cache
# Point crunch.toml waves_dir, runs_dir, db_path, and git_cache_dir at .crunch/…
uv run crunch db init
uv run crunch wave create wave-000-example
cp -r examples/waves/wave-000-example/tasks .crunch/waves/wave-000-example/
cp examples/waves/wave-000-example/wave.yaml .crunch/waves/wave-000-example/
uv run crunch wave freeze wave-000-example
uv run crunch run --wave wave-000-example --task echo-roundtrip --agent echo --model echo-1 --strategy none
uv run crunch matrix run configs/matrix.example.yaml
uv run crunch report --out reports --wave wave-000-example
uv run crunch wave retire wave-000-example
uv run crunch wave export wave-000-example --out exports
uv run crunch doctor
```

Documented subcommands (each accepts `--help`):

- `crunch db init`
- `crunch wave create`
- `crunch wave freeze`
- `crunch run`
- `crunch task validate`
- `crunch matrix run`
- `crunch report`
- `crunch wave retire`
- `crunch wave export`
- `crunch doctor`

For a minimal local matrix over the public example wave with the echo agent, copy
`examples/waves/wave-000-example` into your `waves_dir`, freeze it, then use a small
matrix YAML (echo × `none` / `agents_md` × 2 repeats) instead of `configs/matrix.example.yaml`.

## Tests

```bash
uv run pytest -q
uv run pytest -m docker tests/test_e2e.py -q
```
