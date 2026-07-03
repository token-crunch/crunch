#!/usr/bin/env python3
"""Commit-msg gate: conventional commits with a mandatory task ID.

Required first-line shape:
    <type>(Tnn): <subject>
where <type> is one of feat|fix|docs|test|refactor|perf|chore|build|ci, Tnn is a task
ID from TASKS.md (T01–T99), and the subject is 1–72 characters. Examples:

    feat(T07): materialize workspaces from git and tarball refs
    fix(T14): tear down proxy network when the agent container fails to start

Merge and revert commits produced by git itself are exempt. Exit 0 valid, 1 otherwise.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

HEADER_RE = re.compile(r"^(feat|fix|docs|test|refactor|perf|chore|build|ci)\(T\d{2}\): .{1,72}$")
EXEMPT_RE = re.compile(r"^(Merge |Revert \")")


def main(argv: list[str]) -> int:
    msg_file = Path(argv[0])
    first_line = msg_file.read_text(encoding="utf-8").splitlines()[0] if msg_file.exists() else ""
    if EXEMPT_RE.match(first_line) or HEADER_RE.match(first_line):
        return 0
    print(f"invalid commit message: {first_line!r}")
    print("required: <type>(Tnn): <subject>   e.g.  feat(T07): add verifier runner")
    print("types: feat fix docs test refactor perf chore build ci; Tnn from TASKS.md")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
