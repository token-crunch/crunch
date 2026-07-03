#!/usr/bin/env python3
"""Pre-commit gate: size limits.

  1. Any staged text file longer than 500 lines fails.
  2. Any Python function/method longer than 60 lines (def line through last body line,
     decorators excluded) fails.

Exclusions (files never passed in, via .pre-commit-config.yaml `exclude`): uv.lock,
*.md, tests/fixtures/**. Exit 0 clean, 1 with `path:line: message` per violation.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

MAX_FILE_LINES = 500
MAX_FUNC_LINES = 60


def check_file(path: Path) -> list[str]:
    problems: list[str] = []
    try:
        text = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return problems
    n_lines = text.count("\n") + (0 if text.endswith("\n") or not text else 1)
    if n_lines > MAX_FILE_LINES:
        problems.append(
            f"{path}:1: file has {n_lines} lines (max {MAX_FILE_LINES}) — split the module"
        )
    if path.suffix == ".py":
        problems.extend(check_functions(path, text))
    return problems


def check_functions(path: Path, text: str) -> list[str]:
    problems: list[str] = []
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        return [f"{path}:{exc.lineno or 1}: syntax error prevents function-length check"]
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            end = node.end_lineno or node.lineno
            length = end - node.lineno + 1
            if length > MAX_FUNC_LINES:
                problems.append(
                    f"{path}:{node.lineno}: function `{node.name}` is {length} lines "
                    f"(max {MAX_FUNC_LINES}) — extract helpers"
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
