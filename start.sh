#!/bin/sh
set -eu
CDPATH= cd -P "$(dirname "$0")"

case "${1:-}" in
    --help|-h)
        echo "Usage: ./start.sh [--port PORT] [--no-open] [--no-update] [--data-dir DIR] [--prepare-only]"
        echo "       ./start.sh image | docker"
        exit 0 ;;
    image)
        if [ "$#" -ne 1 ]; then echo "Usage: ./start.sh image" >&2; exit 2; fi
        docker compose pull app
        docker compose up -d --wait app
        echo "Cloud NTE: http://$(docker compose port app 8765)"
        exit 0 ;;
    docker)
        if [ "$#" -ne 1 ]; then echo "Set Docker options in compose.yaml. Usage: ./start.sh docker" >&2; exit 2; fi
        command -v docker >/dev/null || { echo "Install and start Docker with Compose v2." >&2; exit 1; }
        revision=$(git rev-parse --verify HEAD 2>/dev/null || echo development)
        source_compose() { docker compose -f compose.yaml -f packaging/docker/compose-source.yaml "$@"; }
        source_compose build --build-arg "BUILD_SHA=$revision" app
        source_compose up --no-build --pull never --detach --wait app
        binding=$(docker compose port app 8765)
        echo "Cloud NTE: http://$binding"
        exit 0 ;;
esac

# Double-clicking again should not start a second controller or install tools.
if [ "$#" -eq 0 ] && [ -x .venv/bin/python ] && .venv/bin/python scripts/open_running.py; then
    exit 0
fi

case "$(uname -s)-$(uname -m)" in
    Darwin-arm64)
        mac_version=$(sw_vers -productVersion)
        if [ "${mac_version%%.*}" -lt 14 ]; then
            echo "Native OCR requires macOS 14 or newer. Use ./start.sh docker with linux/amd64 support." >&2
            exit 1
        fi
        artifact=uv-aarch64-apple-darwin
        digest=281ea18a5778099f7edeee0a7b20671d14918782de153604c939486f2b8a2791 ;;
    Linux-x86_64)
        artifact=uv-x86_64-unknown-linux-gnu
        digest=954add045f29f93191523175e4aea066996840e86c1b6339dee25f48b15b5ddb ;;
    *) echo "Native launch requires Apple Silicon macOS or x86_64 Linux (glibc). Use ./start.sh docker for linux/amd64 containers." >&2; exit 1 ;;
esac

uv="$PWD/.bootstrap/uv/uv"
if [ ! -x "$uv" ]; then
    if command -v uv >/dev/null; then
        uv=$(command -v uv)
    else
        echo "Downloading uv 0.8.14 for this checkout..."
        mkdir -p .bootstrap/uv
        (
            stage=$(mktemp -d "$PWD/.bootstrap/uv/download-XXXXXX")
            trap 'rm -f "$stage/uv.tgz" "$stage/uv"; rmdir "$stage"' EXIT
            curl -fLsS --retry 2 "https://github.com/astral-sh/uv/releases/download/0.8.14/$artifact.tar.gz" -o "$stage/uv.tgz"
            if command -v sha256sum >/dev/null; then
                actual=$(sha256sum < "$stage/uv.tgz")
            else
                actual=$(shasum -a 256 < "$stage/uv.tgz")
            fi
            [ "${actual%% *}" = "$digest" ] || { echo "The uv download failed its SHA-256 check." >&2; exit 1; }
            tar -xzOf "$stage/uv.tgz" "$artifact/uv" > "$stage/uv"
            chmod 755 "$stage/uv"
            mv -f "$stage/uv" "$uv"
        )
    fi
fi
"$uv" sync --frozen --inexact --no-dev --extra vision --python 3.12
exec "$uv" run --no-sync python scripts/start_source.py "$@"
