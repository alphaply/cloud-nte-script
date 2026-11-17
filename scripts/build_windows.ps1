$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
uv sync --frozen --extra vision --dev
if ($LASTEXITCODE) { exit $LASTEXITCODE }
uv run python scripts/build_release.py @args
exit $LASTEXITCODE
