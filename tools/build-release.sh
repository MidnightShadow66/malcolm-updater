#!/usr/bin/env bash
# Build the transfer client from source in the digest-pinned official Rust image and package
# dist/malcolm-updater-<VERSION>-install.run with its .sha256 (tools/package.py).
# Plain `docker run`, no BuildKit needed. Only `cargo fetch` has network access; testing and the
# static release build run offline with --network=none. Run from a clean, committed tree.
set -euo pipefail
cd "$(dirname "$(realpath "$0")")/.."
: "${RUST_BASE:?Set RUST_BASE to an independently verified rust:1.93.0-bookworm@sha256 digest}"
if [[ ! "$RUST_BASE" =~ ^(docker.io/library/)?rust:1\.93\.0-bookworm@sha256:[a-f0-9]{64}$ ]]; then
  echo 'Refusing mutable or unexpected Rust base image reference' >&2; exit 1
fi
# Source-based build only. No fallback to a precompiled binary.
command -v docker >/dev/null
./tools/check.sh
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
mkdir "$scratch/cargo" "$scratch/out"
# Read-only source; Cargo's registry and build output in the scratch directory, owned by the caller.
rust() {
  docker run --rm --platform linux/amd64 --user "$(id -u):$(id -g)" \
    -e CARGO_HOME=/cargo -e CARGO_TARGET_DIR=/out/target \
    -v "$PWD/updater/source:/src:ro" -v "$scratch/cargo:/cargo" -v "$scratch/out:/out" -w /src "$@"
}
target=x86_64-unknown-linux-gnu
build="RUSTFLAGS='-C target-feature=+crt-static' cargo build --locked --offline --release --target $target"
rust "$RUST_BASE" cargo fetch --locked
rust --network=none "$RUST_BASE" cargo test --locked --offline
rust --network=none "$RUST_BASE" sh -c "$build && rustc -vV > /out/rustc-vV"
python3 tools/package.py "$scratch/out/target/$target/release/malcolm-updater" --rust-base "$RUST_BASE" \
  --rustc-version "$scratch/out/rustc-vV" --build-command "$build" --output dist
