# Build and package verification

Use a controlled Linux amd64 development host. Product release `updater/VERSION` is 0.5.4. The inherited Rust component remains version 0.2.0; its Cargo version is not the deployed product release. Source-built and compatibility packages have different provenance and must remain distinguishable.

## Review gate

Check out the reviewed Git commit; Git guards the source, and the package's `BUILD-PROVENANCE.json` names the commit it was built from. Use approved distribution-signed packages where possible. Record Python, Black, python-dotenv, ruamel.yaml, PyYAML, nginx, OpenSSL, Node.js, rsync, tmux, xz-utils, Git and Docker/BuildKit versions and origins. The 0.5.3 tests use Black 24.10.0, python-dotenv 1.2.2 and ruamel.yaml 0.19.1 in the development environment. Production dependency versions may differ and require their own qualification; no unmanaged production pip installation is required.

```bash
python3 -m black --check --line-length 120 --skip-string-normalization updater tools
./tools/check.sh
```

Apply the prescribed formatter separately when needed and review formatting changes separately from functional changes. Do not format `updater/tests/fixtures/upstream`: those files are exact public upstream evidence with recorded hashes and are excluded in `pyproject.toml`. The review gate runs Python regressions, packaging invariants, JavaScript regressions and shell syntax checks. The source-only image-digest test skips when no generated image exists; run the packaged tests after building the deployment package.

The native migration oracle uses the interpreter running the updater with `-I` isolation. That interpreter must have `python-dotenv` and `ruamel.yaml` installed in its standard environment. User-site-only dependencies are not inherited. Failure to load the dependencies blocks preparation before Malcolm shutdown.

The 0.5.2 catalog route separately uses the absolute installed `release.py web-catalog` script with `/usr/bin/python3 -I -B`, under `runuser -u malcolm`. That script uses the standard library and does not require adding a package directory to `PYTHONPATH`. The focused regressions in `updater/tests/test_052_catalog.py` cover real CLI execution from unrelated directories, inherited safe-path settings, shadow modules, invalid actions and the authenticated HTTP dispatch. Consult the current test report for executed results; those local checks do not replace a live installed-service/browser test.

## Build a new Rust binary from source

The repository contains no executable agent or container image. `tools/build-release.sh` requires a reviewed digest-qualified official Rust base and runs it with plain `docker run` (BuildKit is not needed): `cargo fetch --locked` is the only step with network access; `cargo test` and the static release build (`cargo build --locked --offline --release`, `+crt-static`) run with `--network=none`. No mutable-image fallback is permitted. `Dockerfiles/updater.Dockerfile` is the same recipe for BuildKit hosts and is shipped as a reference.

```bash
export RUST_BASE='rust:1.93.0-bookworm@sha256:REPLACE_WITH_REVIEWED_64_HEX_DIGEST'
./tools/build-release.sh
```

The output is `dist/malcolm-updater-<VERSION>-install.run` and its `.sha256`. `tools/package.py` refuses uncommitted changes in the packaged paths, runs the packaged Python tests and the transfer-process tests against the new binary, and records the source commit, the Rust image, `rustc -vV`, the build command and the binary, image and lockfile digests in `BUILD-PROVENANCE.json`. The payload uses the deterministic archive format described below; the header is `updater/install-run.sh.in` with the version and the payload's SHA-256 filled in. The same commit and image give the same binary and therefore the same installer. Retain the full builder log. Invoking `tools/package.py` with an arbitrary binary does not establish source provenance.

## Package the explicitly inherited compatibility binary

The 0.5.4 compatibility build uses the 0.5.3 deployment archive with SHA-256
`991e513633d0b3a698a7b2636734d6720a06623bbddaf612b6a014e375352d97`.
The transfer executable, image config and layer retain their verified digests.

```bash
python3 tools/package-compatibility.py --baseline /path/to/malcolm-updater-0.5.3-otap-linux-amd64.tar.gz --expected-baseline-sha256 991e513633d0b3a698a7b2636734d6720a06623bbddaf612b6a014e375352d97 --output dist
```

The deployable output is the complete `malcolm-updater-0.5.4-otap-linux-amd64.tar.gz`, paired with `malcolm-updater-0.5.4-source-review.tar.gz`. Publish their matching checksum files and the current evidence dossier. Every subsequent correction requires another numbered full release; standalone patch installers and relabeled existing archives are not release deliverables.

Public code directories are recorded first in parent-before-child order with mode 0755; file members are sorted. USTAR metadata, owner IDs, modes and gzip timestamp are normalized. Packaging the same tree and baseline produces the same bytes. This is packaging reproducibility, not source-to-binary reproducibility. The tool rejects binary artifacts and symlinks in review source and excludes caches, build outputs and stale checksum inventories.

## Native migration evidence

Public fixtures contain exact configuration templates, migration rules and the reviewed function source from Malcolm 26.06.1, 26.07.0, 26.08.0, 26.09.0 and 26.10.0. Each file has SHA-256 provenance and was also checked against the Git blob identifier in the tagged tree. The actual `malcolm-26.10.0-docker_install.zip` was verified against SHA-256 `6eed0c78924658ebc430c19511166dde9a853e23f4730c80500b87f64941cc25`; all 38 relevant files in its nested application archive match the tagged fixtures byte for byte.

Known native functions run in the existing resource-bounded subprocess. Changed functions and helpers require the Bubblewrap runner with a separate network namespace and a disposable configuration copy. The child has a sanitized environment, no production configuration path, and no Docker/network call path. The Python audit guard is defense in depth, not an OS sandbox for arbitrary untrusted code. Changed native code must produce the same result as the supported configuration rules to authorize preparation. Exact test coverage, result counts and unexecuted live tests belong in `TEST-REPORT.md`.

## Supply chain and acceptance

Generate actual image and host-runtime SBOMs with approved tools; scan source, images and dependencies; record tool versions and vulnerability database dates; review licenses and findings. `source-dependencies.cdx.json` is a declared lockfile inventory, not an actual runtime SBOM. Retain source commit, reviewed base digest, lockfile, release digests, test results and approvals. The current workflow does not publish releases.

Live Malcolm/Hedgehog upgrades, interrupted operations, actual directory/data migrations, auth modes, transfer continuity and load behavior require validation in a test environment. External source review and upstream maintainer acceptance remain separate gates. Neither packaging mode nor local test success is a certification or a signed attestation.
