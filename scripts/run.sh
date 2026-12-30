#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
if [ "$#" -eq 0 ]; then
  exec ./scripts/reproduce.sh
fi
case "$1" in W10|W17) week=$1 ;; *) echo "expected W10 or W17" >&2; exit 2;; esac
shift
exec python3 -B scripts/budget.py "$week" -- python3 -B scripts/observe.py "$week" "$@"
