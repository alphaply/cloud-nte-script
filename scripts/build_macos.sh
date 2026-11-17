#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
uv sync --frozen --extra vision --dev
uv run python scripts/build_release.py "$@"
