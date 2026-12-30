#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
test "$#" -eq 1 || exit 2
case "$1" in
  starvation) testname=Starvation ;;
  preemption) testname=Preemption ;;
  topology) testname=Topology ;;
  bad-model) testname='Bad(Model|Rollout)' ;;
  telemetry) testname=Telemetry; python3 -B scripts/observe.py --self-test ;;
  picker) testname=Picker; ./scripts/render-router.sh ;;
  *) echo "Choose starvation, preemption, topology, bad-model, telemetry or picker." >&2; exit 2 ;;
esac
echo 'Deterministic local fixture. No cluster policy or hardware is changed.'
output=$(go test -race -count=1 -v ./internal/controller -run "^Test$testname\$" 2>&1) || {
  printf '%s\n' "$output" >&2
  exit 1
}
printf '%s\n' "$output"
printf '%s\n' "$output" | grep -Eq "^--- PASS: Test$testname " || {
  echo "No matching successful fixture" >&2
  exit 1
}
