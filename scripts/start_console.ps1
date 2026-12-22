$ErrorActionPreference = 'Stop'
Push-Location (Join-Path $PSScriptRoot '..')
try {
    & uv run --extra vision cloud-nte console @args
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
