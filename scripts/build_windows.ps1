$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
uv sync --frozen --extra vision --dev
if ($LASTEXITCODE) { exit $LASTEXITCODE }
uv run python scripts/export_openapi.py
npm --prefix frontend ci --no-audit --no-fund
npm --prefix frontend run generate:api
npm --prefix frontend run build
if ($LASTEXITCODE) { exit $LASTEXITCODE }
uv run python scripts/prepare_runtime.py
if ($LASTEXITCODE) { exit $LASTEXITCODE }
uv run pyinstaller --noconfirm packaging/cloud-nte.spec
exit $LASTEXITCODE
