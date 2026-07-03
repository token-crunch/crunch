#!/usr/bin/env bash
set -euo pipefail

WORKSPACE_DIR="${WORKSPACE_DIR:-/workspace}"
TARGET="${WORKSPACE_DIR}/ECHO.txt"
EXPECTED="ECHO-TASK-SENTINEL"

if [[ ! -f "${TARGET}" ]]; then
    exit 1
fi

if [[ "$(head -n1 "${TARGET}")" == "${EXPECTED}" ]]; then
    exit 0
fi

exit 1
