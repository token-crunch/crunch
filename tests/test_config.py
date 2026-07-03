"""Tests for crunch.config."""

from __future__ import annotations

from pathlib import Path

import pytest

from crunch.config import HarnessConfig, load_config
from crunch.errors import ConfigError


def _minimal_paths_toml(tmp_path: Path) -> str:
    return f"""
schema_version = 1

[paths]
waves_dir = "{tmp_path / "waves"}"
runs_dir = "{tmp_path / "runs"}"
db_path = "{tmp_path / "results.db"}"
git_cache_dir = "{tmp_path / "git-cache"}"
"""


def test_load_example_config(tmp_path: Path) -> None:
    example = Path("crunch.toml.example").read_text(encoding="utf-8")
    waves = tmp_path / "waves"
    runs = tmp_path / "runs"
    db = tmp_path / "results.db"
    git_cache = tmp_path / "git-cache"
    agents = tmp_path / "agents"
    pricing = tmp_path / "pricing.yaml"

    customized = example
    customized = customized.replace(
        'waves_dir     = "~/crunch-data/waves"', f'waves_dir = "{waves}"'
    )
    customized = customized.replace('runs_dir      = "~/crunch-data/runs"', f'runs_dir = "{runs}"')
    customized = customized.replace(
        'db_path       = "~/crunch-data/results.db"', f'db_path = "{db}"'
    )
    customized = customized.replace(
        'git_cache_dir = "~/crunch-data/git-cache"',
        f'git_cache_dir = "{git_cache}"',
    )
    customized = customized.replace('agents_dir    = "configs/agents"', f'agents_dir = "{agents}"')
    customized = customized.replace(
        'pricing_file  = "configs/pricing.yaml"',
        f'pricing_file = "{pricing}"',
    )

    config_path = tmp_path / "crunch.toml"
    config_path.write_text(customized, encoding="utf-8")

    cfg = load_config(config_path)

    assert isinstance(cfg, HarnessConfig)
    assert cfg.waves_dir == waves
    assert cfg.runs_dir == runs
    assert cfg.db_path == db
    assert cfg.git_cache_dir == git_cache
    assert cfg.agents_dir == agents
    assert cfg.pricing_file == pricing
    assert cfg.docker_binary == "docker"
    assert cfg.docker_memory == "8g"
    assert cfg.docker_cpus == 4.0
    assert cfg.docker_pids_limit == 4096
    assert cfg.max_infra_retries == 2
    assert cfg.backoff_seconds == 30
    assert cfg.keep_workspace_tarball is True


def test_defaults_applied(tmp_path: Path) -> None:
    config_path = tmp_path / "crunch.toml"
    config_path.write_text(_minimal_paths_toml(tmp_path), encoding="utf-8")

    cfg = load_config(config_path)

    assert cfg.agents_dir == Path("configs/agents")
    assert cfg.pricing_file == Path("configs/pricing.yaml")
    assert cfg.docker_binary == "docker"
    assert cfg.docker_memory == "8g"
    assert cfg.docker_cpus == 4.0
    assert cfg.docker_pids_limit == 4096
    assert cfg.max_infra_retries == 2
    assert cfg.backoff_seconds == 30
    assert cfg.keep_workspace_tarball is True


def test_unknown_key_rejected(tmp_path: Path) -> None:
    config_path = tmp_path / "crunch.toml"
    config_path.write_text(
        _minimal_paths_toml(tmp_path) + '\n[docker]\nmemori = "8g"\n',
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="memori"):
        load_config(config_path)


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_config(tmp_path / "missing.toml")
