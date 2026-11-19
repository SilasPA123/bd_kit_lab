#!/usr/bin/env bash
# macOS double-click wrapper. The real script is plain-console.sh, next to this file.
exec "$(dirname "$0")/plain-console.sh" "$@"
