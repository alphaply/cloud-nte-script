#!/bin/sh
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
exec /bin/sh "$(dirname "$0")/start.sh" "$@"
