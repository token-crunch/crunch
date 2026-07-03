"""Tests for the crunch CLI."""

from __future__ import annotations

from typer.testing import CliRunner

from crunch import __version__
from crunch.cli import app

runner = CliRunner()


def test_version_flag() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_unknown_command_fails() -> None:
    result = runner.invoke(app, ["definitely-not-a-command"])
    assert result.exit_code != 0
    output_lower = result.output.lower()
    assert "usage" in output_lower or "error" in output_lower
