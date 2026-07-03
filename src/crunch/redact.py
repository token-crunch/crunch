"""Secret redaction for captured text artifacts."""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

REDACTED = "[REDACTED]"

STATIC_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"sk-ant-[A-Za-z0-9_-]{10,}"),  # Anthropic API keys
    re.compile(r"sk-[A-Za-z0-9_-]{20,}"),  # OpenAI / OpenRouter-style keys
    re.compile(r"AKIA[0-9A-Z]{16}"),  # AWS access key IDs
    re.compile(r"ghp_[A-Za-z0-9]{36}"),  # GitHub personal access tokens
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]{20,}"),  # bearer tokens
)


class Redactor:
    """Redact static secret patterns and configured runtime secret values."""

    def __init__(self, secret_values: Sequence[str] = ()) -> None:
        self._patterns = STATIC_PATTERNS
        self._secret_values = tuple(value for value in secret_values if value)

    def redact(self, text: str) -> str:
        result = text
        for pattern in self._patterns:
            result = pattern.sub(REDACTED, result)
        for secret in self._secret_values:
            result = result.replace(secret, REDACTED)
        return result

    def has_secrets(self, text: str) -> bool:
        if any(pattern.search(text) for pattern in self._patterns):
            return True
        return any(secret in text for secret in self._secret_values)

    def redact_file(self, path: Path) -> bool:
        original = path.read_text(encoding="utf-8")
        redacted = self.redact(original)
        if redacted == original:
            return False
        path.write_text(redacted, encoding="utf-8")
        return True
