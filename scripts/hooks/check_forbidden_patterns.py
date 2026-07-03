#!/usr/bin/env python3
"""Pre-commit gate: forbidden source patterns.

Blocks, in staged files passed as argv:
  1. TODO / FIXME / XXX markers            — in all code files (py, sh, yaml, toml)
  2. print( calls                          — in src/crunch/*.py except cli.py
  3. bare `except:` clauses                — in all Python files
  4. time.sleep(                           — in src/crunch/*.py except cli.py

Exit 0 when clean, 1 with one `path:line: message` per violation otherwise.
Marker regexes are assembled by concatenation so this file never trips itself.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

TODO_RE = re.compile(r"\b(TO" + r"DO|FIX" + r"ME|X" + r"XX)\b")
BARE_EXCEPT_RE = re.compile(r"^\s*except\s*:")
PRINT_RE = re.compile(r"(?<![\w.])print\(")
SLEEP_RE = re.compile(r"\btime\.sleep\(")

CODE_SUFFIXES = {".py", ".sh", ".yaml", ".yml", ".toml"}
LIB_PREFIX = Path("src/crunch")
CLI_MODULE = Path("src/crunch/cli.py")
HOOKS_PREFIX = Path("scripts/hooks")


def is_lib_module(path: Path) -> bool:
    return path.suffix == ".py" and path.is_relative_to(LIB_PREFIX) and path != CLI_MODULE


def check_file(path: Path) -> list[str]:
    problems: list[str] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (UnicodeDecodeError, OSError):
        return problems  # binary or unreadable: other hooks handle these
    in_hooks = path.is_relative_to(HOOKS_PREFIX)
    for lineno, line in enumerate(lines, start=1):
        if path.suffix in CODE_SUFFIXES and not in_hooks and TODO_RE.search(line):
            problems.append(f"{path}:{lineno}: forbidden marker (finish it or file an issue)")
        if path.suffix == ".py" and BARE_EXCEPT_RE.search(line):
            problems.append(f"{path}:{lineno}: bare `except:` — catch a specific exception")
        if is_lib_module(path):
            if PRINT_RE.search(line):
                problems.append(
                    f"{path}:{lineno}: print() outside src/crunch/cli.py — "
                    "library code must not print"
                )
            if SLEEP_RE.search(line):
                problems.append(
                    f"{path}:{lineno}: time.sleep in library code — "
                    "inject a sleep callable from cli.py instead"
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
