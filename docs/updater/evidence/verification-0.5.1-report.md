# Malcolm Updater 0.5.1 — verification evidence

Date: 2026-12-03. No production host was accessed or changed.

## Release scope

This version changes the Python configuration planner, pre-install review gate,
configuration/runtime verification, recovery workflow, audit export and management
controls. The transfer agent is the exact inherited Rust 0.2.0 executable and
image config/layer from the checksum-verified updater 0.5.0 package. Compatibility
packaging does not constitute a new Rust or Docker build.

## Executed gates

The final source gate is `tools/check.sh`, executed with Python 3.12.16 in a local
virtual environment. Test dependencies: python-dotenv 1.0.1, ruamel.yaml 0.18.6,
ruamel.yaml.clib 0.2.15, Black 24.10.0, PyYAML 6.0.2. The tests use synthetic values
and public upstream defaults. No customer ENV contents are included.

| Verification | Result |
|---|---|
| Complete Python application regression discovery | 256 test methods: 249 passed, 7 explicitly skipped |
| Compatibility packaging invariants | 7 passed |
| JavaScript regression checks | 25 passed |
| Black style: 120 columns, skip string normalization | Passed for all maintained Python files; exact upstream fixtures excluded |
| Shell syntax for install/build/process scripts | Passed |
| Official source fixture integrity | SHA-256 and Git blob hash verified for every recorded file |
| Actual 26.10.0 application asset | SHA-256 verified; 38 relevant native/template/rules files match tagged source bytes |
| Original 0.5.0 baseline | External digest and all 97 internal checksum entries verified |
| Inherited executable, image config and image layer | Exact pinned digests verified; only image manifest tag changes |

The seven source-run skips are four root ownership cases, one packaged-image case
(source-only tree contains no image), one Unix-socket transport test refused by
the execution environment, and one real nginx fixture because nginx is absent.
HTTP authorization is additionally exercised against the actual handler through
an in-memory transport. This is not a live socket/TLS/nginx result. The packaged
image case is exercised separately after assembly; final package receipts are
provided in `RELEASE-VALIDATION.txt` alongside the delivered artifacts.

The aggregate above includes 129 new Python methods: 52 migration/recovery API,
27 model/native-reference, 14 prepared-review workflow, 22 audit/verification
workflow, 10 runtime-environment and 4 final-boundary methods. Generated subcases
below are included in those methods, not added a second time to the total.

## Configuration compatibility coverage

| Generated cases | Count |
|---|---:|
| Every official scalar value-map branch in target 26.10.0 | 28 |
| Direct variable-copy rules with customized source values | 45 |
| Official removed-variable assignments | 86 |
| Official ENV file renames | 3 |
| Source version/profile combinations | 10 |

The source versions are 26.06.1, 26.07.0, 26.08.0, 26.09.0 and 26.10.0, each with
Malcolm and Hedgehog profiles, against target 26.10.0. The same-version fixture
checks idempotence; the installer still refuses a same-version upgrade. Every
modeled pass is compared with the real reviewed native function on temporary
copies. This matrix verifies configuration semantics, not complete VM upgrades.

The security regression reproduces the reported Arkime failure: the public
legacy default maps to an empty host assignment, remains empty after native
migration and is never restored. A customized source PIN is preserved. An
unexpected nonempty host PIN remains a real audit failure; there is no generic
exception for generated or secret variables.

Other tested boundaries include missing/new/default variables, empty required
files, duplicate keys, interpolation, multiline syntax, source-template fallback,
first-alias semantics, ordered snapshot behavior, bounded chains/cycles,
source-release stability, changed rules/templates/control/backup/Compose,
plan integrity, unknown custom values, required Compose ENV sources, private
report permissions, redaction, path traversal and symlinks.

Data relocation cases verify original device/inode identity, distinguish a move
from a copy, detect missing moves and populated destinations, and block
cross-filesystem/chained/overlapping relocations before installation. They do
not checksum a live database or prove complete data preservation.

## Workflow and recovery evidence

Preparation creates a concrete plan. Install consumes the same reviewed plan;
ENV, source, Compose or artifact drift invalidates it. The tests confirm that
host installation does not redownload, re-resolve or silently generate a new plan.

The recovery orchestration test uses real synthetic application ZIPs, real
checksum verification/extraction, semantic three-way Compose reconstruction,
native configuration simulation and the final read-only audit. Only observing
the current Docker version is mocked. The complete live tree, original backup,
old audit, previous review reference and installation checkpoint remain
byte-identical. New evidence is written separately. Historical evidence absent
from the original transaction is labeled unavailable rather than invented.

Runtime tests compare Compose-resolved environment values with inspected
container environments, distinguish empty and explicitly unset variables,
reject duplicates/stale values and redact values from mismatch reports.
Configuration-only and runtime-only operations cannot approve an installation.
Full verification requires configuration before/after runtime and the recorded
independent-updater lifecycle snapshot. Recovery cannot bypass this requirement
or authorize a retry start.

## Scope not executed here

Docker image loading, a full Malcolm/Hedgehog upgrade, actual container lifecycle,
live transfers, nginx/TLS behavior, browser layout, LDAP/Keycloak, real traffic
processing and host performance were not tested in this environment. No claim
about those live outcomes is inferred from unit or native-function tests.

No new Rust compilation, Docker source build, source-to-binary reproducibility
proof, full runtime SBOM, independent vulnerability/license review or external
approval was performed. The source-build recipe remains separate and requires
a reviewed digest-pinned base. Live Malcolm-Test integration and an acceptance
acceptance run are required before production acceptance.

Historical 0.5.0 evidence is retained under `evidence/baseline-0.5.0-report.md`
and the earlier evidence files. It is not counted as a new 0.5.1 execution.

## Reproduction

On a controlled development host with the required Python/Node tools installed:

```bash
./tools/check.sh
```

The source archive contains all test cases, exact upstream fixtures, licenses,
notices and provenance. The fixture files must not be reformatted: their exact
bytes form part of the compatibility evidence. The internal checksums cover the
complete delivered source inventory and the deployed test package separately.
