"""Tests for crunch.errors."""

from __future__ import annotations

from crunch.errors import TaskValidationError


def test_taskvalidationerror_carries_errors() -> None:
    err = TaskValidationError(["a", "b"])
    assert err.errors == ["a", "b"]
