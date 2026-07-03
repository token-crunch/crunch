"""Tests for secret redaction."""

from __future__ import annotations

from pathlib import Path

from crunch.redact import REDACTED, Redactor

FIXTURE_DIR = Path("tests/fixtures/redact")


def test_static_patterns_redacted() -> None:
    samples = [
        "sk-ant-" + "A" * 24,
        "sk-" + "B" * 24,
        "AKIA" + "C" * 16,
        "ghp_" + "D" * 36,
        "Bearer " + "E" * 24,
    ]
    redactor = Redactor()
    for sample in samples:
        assert redactor.has_secrets(sample)
        assert redactor.redact(f"prefix {sample} suffix") == f"prefix {REDACTED} suffix"


def test_runtime_secret_redacted() -> None:
    redactor = Redactor(["s3cr3t-value"])
    text = "token=s3cr3t-value nested={'key': 's3cr3t-value'}"
    redacted = redactor.redact(text)
    assert "s3cr3t-value" not in redacted
    assert redacted.count(REDACTED) == 2


def test_has_secrets_false_positive_free() -> None:
    sample = (FIXTURE_DIR / "clean_diff.txt").read_text(encoding="utf-8")
    redactor = Redactor()
    assert redactor.redact(sample) == sample
    assert redactor.has_secrets(sample) is False


def test_redact_file_in_place(tmp_path: Path) -> None:
    path = tmp_path / "log.txt"
    path.write_text("before s3cr3t-value after\n", encoding="utf-8")
    changed = Redactor(["s3cr3t-value"]).redact_file(path)
    assert changed is True
    assert path.read_text(encoding="utf-8") == f"before {REDACTED} after\n"

    unchanged = Redactor(["s3cr3t-value"]).redact_file(path)
    assert unchanged is False
