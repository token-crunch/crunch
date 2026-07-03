#!/usr/bin/env python3
"""Pre-commit gate: secret patterns.

Blocks staged files containing strings shaped like API credentials. The pattern set
MUST stay byte-for-byte in sync with `crunch.redact.STATIC_PATTERNS` (T09) — if you
change one, change both in the same commit.

Tests that need a fake key MUST construct it at runtime (e.g. `"sk-ant-" + "x" * 24`)
so no literal ever exists in the tree; see GUARDRAILS.md §5.

Exit 0 clean, 1 with `path:line: message` per violation.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"sk-ant-[A-Za-z0-9_-]{10,}"),          # Anthropic API keys
    re.compile(r"sk-[A-Za-z0-9_-]{20,}"),              # OpenAI / OpenRouter-style keys
    re.compile(r"AKIA[0-9A-Z]{16}"),                   # AWS access key IDs
    re.compile(r"ghp_[A-Za-z0-9]{36}"),                # GitHub personal access tokens
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]{20,}"),  # bearer tokens
)


def check_file(path: Path) -> list[str]:
    problems: list[str] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (UnicodeDecodeError, OSError):
        return problems
    for lineno, line in enumerate(lines, start=1):
        for pattern in SECRET_PATTERNS:
            if pattern.search(line):
                problems.append(
                    f"{path}:{lineno}: matches secret pattern `{pattern.pattern}` — "
                    "never commit credentials; build fake keys at runtime in tests"
                )
    return problems


def main(argv: list[str]) -> int:
    all_problems: list[str] = []
    for name in argv:
        all_problems.extend(check_file(Path(name)))
    for problem in all_problems:
        print(problem)
    return 1 if all_problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
