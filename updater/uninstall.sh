#!/bin/bash
# Remove Malcolm Updater from this Malcolm or Hedgehog host. Run as root (su -) with --yes.
# What is removed, and what stays, is listed in scripts/uninstall.py.
set -eu
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
cd -- "$(dirname -- "$(realpath -- "$0")")"
exec python3 -B scripts/uninstall.py "$@"
