#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
export PYTHONDONTWRITEBYTECODE=1
make test
python3 -m unittest discover -s scripts -p 'test_*.py'
python3 scripts/observe.py --self-test
echo 'Local policy and capture tests only. Run make envtest for API and rendered schema tests.'
