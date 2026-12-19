#!/usr/bin/env bash
set -euo pipefail
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
cd -- "$(dirname -- "$(realpath -- "$0")")"
sha256sum --quiet -c SHA256SUMS
# Release archives use normalized timestamps. An old timestamp-based bytecode
# cache can otherwise match a same-sized replacement source file.
find scripts -type f -name '*.pyc' -delete
# --join PROFILE joins this Hedgehog to Malcolm; --enroll-profile is the earlier name and stays valid.
if [[ ${1:-} == --join || ${1:-} == --enroll-profile ]]; then
    [[ $# == 2 ]]
    exec python3 scripts/sensor_agent.py enroll "$2"
fi
exec python3 scripts/setup.py "$@"
