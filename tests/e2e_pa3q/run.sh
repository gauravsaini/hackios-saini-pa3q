#!/usr/bin/env bash
set -u
exec python3 -B "$(dirname "$0")/run_e2e.py" "$@"
