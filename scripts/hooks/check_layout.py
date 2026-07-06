#!/usr/bin/env python3
"""Pre-commit gate: repository layout.

Every staged file must match an allowlisted location derived from SPEC.md §4.
Adding a file anywhere else fails the commit — extend SPEC §4 first, then this list
(in the same commit, with a spec-referencing justification in the commit body).

Exit 0 clean, 1 with `path: message` per violation.
"""

from __future__ import annotations

import fnmatch
import sys
from pathlib import PurePosixPath

ALLOWED_GLOBS: tuple[str, ...] = (
    # docs and repo metadata
    "SPEC.md",
    "TASKS.md",
    "ACCEPTANCE.md",
    "GUARDRAILS.md",
    "IMPROVEMENTS.md",
    "README.md",
    "specs/README.md",
    "specs/S*.md",
    "LICENSE",
    ".gitignore",
    ".python-version",
    "pyproject.toml",
    "uv.lock",
    "ruff.toml",
    ".pyscn.toml",
    ".pre-commit-config.yaml",
    "crunch.toml.example",
    # source
    "src/crunch/*.py",
    "src/crunch/report/*.py",
    "src/crunch/agents/*.py",
    # docker images
    "images/README.md",
    "images/*/Dockerfile",
    # configs
    "configs/agents/*.yaml",
    "configs/pricing.yaml",
    "configs/matrix.example.yaml",
    # example wave (public fixture)
    "examples/waves/*/wave.yaml",
    "examples/waves/*/tasks/*/*",
    "examples/waves/*/tasks/*/*/*",
    # hooks and CI
    "scripts/hooks/*.py",
    ".github/workflows/*.yml",
    # tests
    "tests/*.py",
    "tests/fixtures/*",
    "tests/fixtures/*/*",
    "tests/fixtures/*/*/*",
    "tests/fixtures/*/*/*/*",
)


def is_allowed(rel: str) -> bool:
    posix = PurePosixPath(rel).as_posix()
    return any(fnmatch.fnmatch(posix, pattern) for pattern in ALLOWED_GLOBS)


def main(argv: list[str]) -> int:
    problems = [
        f"{name}: outside the SPEC.md §4 layout — update SPEC §4 and this allowlist first"
        for name in argv
        if not is_allowed(name)
    ]
    for problem in problems:
        print(problem)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
