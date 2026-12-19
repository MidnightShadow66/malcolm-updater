#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/../.."
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
layer=$(tar -xOf updater.tar manifest.json | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["Layers"][0])')
tar -xOf updater.tar "$layer" | tar -x -C "$scratch" usr/local/bin/malcolm-updater
# The packaged client from the image; transfer.py starts the sender (scripts/policy_server.py) itself.
export PYTHONDONTWRITEBYTECODE=1 UPDATER_TEST_BINARY="$scratch/usr/local/bin/malcolm-updater"
python3 source/tests/transfer.py
