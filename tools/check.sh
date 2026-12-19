#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$(realpath "$0")")/.."
export PYTHONDONTWRITEBYTECODE=1
python3 -m black --check --line-length 120 --skip-string-normalization updater tools
python3 -m unittest discover -s updater/tests -v
python3 -m unittest discover -s tools/tests -v
for test in updater/tests/*.js; do node "$test"; done
for script in updater/install*.sh updater/source/tests/*.sh tools/*.sh; do bash -n "$script"; done
