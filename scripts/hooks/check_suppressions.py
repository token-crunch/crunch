#!/usr/bin/env python3
"""Pre-commit gate: no unjustified suppressions in Python files.

Rules (see GUARDRAILS.md §4):
  1. Plain `type: ignore` comments are banned outright — use basedpyright's
     rule-specific form instead.
  2. pyright suppressions must name a specific rule AND carry a trailing justification:
         x = f()  # pyright: ignore[reportUnknownMemberType]  # SDK stub lacks types
  3. noqa suppressions must name specific rule code(s) AND carry a trailing
     justification:
         subprocess.run(argv)  # noqa: S603  # argv from validated config, no shell=True

Exit 0 clean, 1 with `path:line: message` per violation.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

TYPE_IGNORE_RE = re.compile(r"#\s*type:\s*ignore")
PYRIGHT_ANY_RE = re.compile(r"#\s*pyright:\s*ignore")
PYRIGHT_OK_RE = re.compile(r"#\s*pyright:\s*ignore\[[A-Za-z][A-Za-z0-9]*\]\s+#\s*\S.*")
NOQA_ANY_RE = re.compile(r"#\s*noqa")
NOQA_OK_RE = re.compile(r"#\s*noqa:\s*[A-Z]+[0-9]+(?:\s*,\s*[A-Z]+[0-9]+)*\s+#\s*\S.*")


def check_line(path: Path, lineno: int, line: str) -> list[str]:
    problems: list[str] = []
    if TYPE_IGNORE_RE.search(line):
        problems.append(
            f"{path}:{lineno}: `type: ignore` is banned — "
            "use `pyright: ignore[ruleName]  # justification`"
        )
    if PYRIGHT_ANY_RE.search(line) and not PYRIGHT_OK_RE.search(line):
        problems.append(
            f"{path}:{lineno}: pyright suppression needs a rule name and a trailing "
            "justification comment"
        )
    if NOQA_ANY_RE.search(line) and not NOQA_OK_RE.search(line):
        problems.append(
            f"{path}:{lineno}: noqa needs specific rule code(s) and a trailing "
            "justification comment"
        )
    return problems


def main(argv: list[str]) -> int:
    all_problems: list[str] = []
    for name in argv:
        path = Path(name)
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (UnicodeDecodeError, OSError):
            continue
        for lineno, line in enumerate(lines, start=1):
            all_problems.extend(check_line(path, lineno, line))
    for problem in all_problems:
        print(problem)
    return 1 if all_problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
