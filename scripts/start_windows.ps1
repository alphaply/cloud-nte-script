$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$env:PYTHONUTF8 = '1'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)

function Get-LocalUv {
    $folder = Join-Path (Get-Location) '.bootstrap\uv'
    $exe = Join-Path $folder 'uv.exe'
    if (Test-Path -LiteralPath $exe -PathType Leaf) { return $exe }
    $installed = Get-Command uv.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($installed) { return $installed.Source }

    Write-Host 'Downloading uv 0.8.14 for this checkout...'
    [void][IO.Directory]::CreateDirectory($folder)
    $temp = Join-Path $folder ([guid]::NewGuid().ToString('N'))
    $zip = "$temp.zip"
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        $ProgressPreference = 'SilentlyContinue'
        $url = 'https://github.com/astral-sh/uv/releases/download/0.8.14/uv-x86_64-pc-windows-msvc.zip'
        Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $zip
        $sha = [Security.Cryptography.SHA256]::Create()
        $stream = [IO.File]::OpenRead($zip)
        try { $digest = [BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-', '') }
        finally { $stream.Dispose(); $sha.Dispose() }
        if ($digest -ne '3f68ab95d2856e6b238e0e3f4255a723ccdc2cf1d4b8e53f5a4f5a47b645dc72') {
            throw 'The uv download failed its SHA-256 check. Run start.bat again.'
        }
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $archive = [IO.Compression.ZipFile]::OpenRead($zip)
        try {
            [IO.Compression.ZipFileExtensions]::ExtractToFile($archive.GetEntry('uv.exe'), $temp)
        } finally { $archive.Dispose() }
        try { [IO.File]::Move($temp, $exe) }
        catch [IO.IOException] { if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { throw } }
    } finally {
        Remove-Item -LiteralPath $zip, $temp -Force -ErrorAction SilentlyContinue
    }
    return $exe
}

try {
    if ($args.Count -and $args[0] -in '--help', '-h') {
        Write-Host 'Usage: start.bat [--port PORT] [--no-open] [--no-update] [--data-dir DIR] [--prepare-only]'
        Write-Host '       start.bat image | docker'
        exit 0
    }
    if ($args.Count -and $args[0] -eq 'image') {
        if ($args.Count -ne 1) { throw 'Usage: start.bat image' }
        & docker compose pull app
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        & docker compose up -d --wait app
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        $binding = docker compose port app 8765
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        Write-Host "Cloud NTE: http://$binding"
        exit 0
    }
    if ($args.Count -and $args[0] -eq 'docker') {
        if ($args.Count -gt 1) { throw 'Set Docker options in compose.yaml. Usage: start.bat docker' }
        if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { throw 'Install and start Docker with Compose v2.' }
        $revision = 'development'
        if ((Test-Path -LiteralPath '.git') -and (Get-Command git -ErrorAction SilentlyContinue)) {
            $headSha = git rev-parse --verify HEAD 2>$null
            if ($LASTEXITCODE -eq 0) { $revision = $headSha }
        }
        $sourceCompose = @('-f', 'compose.yaml', '-f', 'packaging/docker/compose-source.yaml')
        & docker compose @sourceCompose build --build-arg "BUILD_SHA=$revision" app
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        & docker compose @sourceCompose up --no-build --pull never --detach --wait app
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        $binding = docker compose port app 8765
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        Write-Host "Cloud NTE: http://$binding"
        exit 0
    }
    if (-not $args.Count -and (Test-Path -LiteralPath '.venv\Scripts\python.exe' -PathType Leaf)) {
        & .\.venv\Scripts\python.exe scripts\open_running.py
        if ($LASTEXITCODE -eq 0) { exit 0 }
    }
    $arch = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
    if ($arch -ne 'AMD64') { throw 'Native Windows requires x64. Use start.bat docker with linux/amd64 support.' }
    $uv = Get-LocalUv
    & $uv sync --frozen --inexact --no-dev --extra vision --python 3.12
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    & $uv run --no-sync python scripts/start_source.py @args
    exit $LASTEXITCODE
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
