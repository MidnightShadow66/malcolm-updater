# Independent source code review dossier — 0.5.3

## Scope and architecture

Version 0.5.3 adds pre-download host configuration checks and support for the reviewed pre-26.10 target migration functions. Version 0.5.2 added an absolute, isolated release-catalog entrypoint and retains the configuration migration and verification mechanism introduced in 0.5.1. The catalog worker runs the installed `release.py web-catalog` with Python `-I -B`, still as `malcolm`; it no longer imports `release` through a `python -c` command that depends on the working directory. Every deployable correction is delivered as a numbered full release with source, checksums and provenance, rather than a separate patch installer.

The 0.5.1 migration correction addressed an official empty-string mapping being treated as absent, which allowed restoration of the retired Arkime WISE default PIN and then falsely rejected the native result. The retained mechanism also covers default additions, required files, source-template fallback, ordered copies, repeated migration passes and filesystem relocation evidence. The test environment distribution inherits the verified 0.5.0 static agent binary and records that lineage. It is not proof that the supplied source reproduces that binary.

```mermaid
flowchart LR
  B[Browser] -->|TLS 443 /updater/| N[Malcolm nginx]
  N -->|Unix socket 0660| W[Root Python management service]
  W --> J[Host upgrade and configuration engine]
  J --> D[Docker / native Malcolm lifecycle]
  J --> R[Signed release catalogue and staging]
  R -->|Read-only catalogue| T[Independent Python sender container UID 10001]
  T <-->|mTLS 8448| H[Rust Hedgehog agent UID 10001]
  H --> S[Local sensor staging and receipts]
```

Trust boundaries: browser-to-nginx; nginx-to-host Unix socket; root web service-to-host tools/Docker; signed release metadata-to-untrusted archives; mutually authenticated sensor-to-sender; sensor-to-local state. The independent Compose project is an availability requirement, not a sandbox for the root web service. Malcolm nginx may be stopped temporarily while the backend and sender remain active.

## Active code map

| Area | Source |
|---|---|
| HTTP/session/auth and request validation | `updater/scripts/webserver.py`, `webbridge.py`, `web_questions.py` |
| Upgrade orchestration, semantic merge and runtime checks | `application.py`, `compose_merge.py`, `runtime_validation.py`, `lifecycle.py`, `fleet.py` |
| Configuration planning, evidence binding and audit | `config_migration.py`; schema-2 expectations and value-free reports |
| Reviewed native migration oracle | `migration_native.py`; isolated private configuration copy, reviewed function hashes |
| Public source/version evidence | `updater/tests/fixtures/upstream/`; tagged hashes, actual installation ZIP comparison |
| Download, release source and archive validation | `release.py`, `registry_builder.py`, `offline-download.py`, `release_status.py` |
| Isolated catalog entrypoint and dispatch regressions | `release.py web-catalog`, `webserver.py`; `updater/tests/test_052_catalog.py` |
| Signing, catalogue, sensor authorization, locks and quotas | `catalog.py`, `policy_server.py`, `transfer_policy.py`, `transfer_guard.py` |
| Bootstrap, certificates, host mounts and permissions | `setup.py`, `host_runtime.py`, `permissions.py`, `cache_permissions.py` |
| nginx compatibility and route migration | `proxy_install.py` |
| Rust agent and legacy sender | `updater/source/src` (client used in the deployed sensor; host sender currently Python) |
| UI | `updater/web/` |
| Historical reference utility | `updater/source/scripts/preflight.py` - not deployed; used by a legacy transfer test |
| Deployment and build | installers, Compose, systemd, Dockerfile, `tools/` |

## Security review priorities / open risks

| ID | Risk or review question | Priority / disposition |
|---|---|---|
| R01 | Root HTTP backend and own session/auth code; potential escalation through bridge or arguments | High; independent review and separate least-privilege worker redesign |
| R02 | Host Docker access, native scripts, symlinks, archive extraction, command/argument injection | High; review all privileged call paths, path validation and TOCTOU |
| R03 | Archive/source authenticity vs integrity; trust of GitHub release metadata, registry manifests, signing keys and local images | High; verify trust model and source build, signed provenance and key rotation |
| R04 | TLS identity, enrollment, certificate expiry/revocation, request scope, replay/downgrade | High; independent protocol and cryptographic review |
| R05 | Interrupted migration, rollback, restore and system lifecycle including concurrent downloads | High; live acceptance and failure-injection tests |
| R06 | Legacy template recognition from locally available older images; unknown custom configurations | High; validate exact templates and trust of local image provenance |
| R07 | Lock lifetime per chunk, disk/quota limits and denial-of-service/resource exhaustion | High; concurrency, load and fuzz tests; no claim of whole-session lock |
| R08 | Host Python libraries bind-mounted into scratch image; dynamic host dependencies and OS updates | High; full host/image inventory and evaluate native packaging |
| R09 | Client Rust binary reused in compatibility package; source-to-binary proof absent | High; rebuild from source and independently verify |
| R10 | Web proxy auth modes; Basic fixture only, not actual LDAP/Keycloak configuration | High; test real modes and CSRF/authz boundaries |
| R11 | Upstream conventions, formatting, scan evidence and license ownership | High; all gates before upstream/production |
| R12 | Migration model/native divergence, unsupported rules, repeated transforms, unknown target semantics | High; review all modeled branches and source bindings; unknown native code must block preparation |
| R13 | Native oracle isolation and dependency drift | High; only hash-reviewed functions execute; Python audit hooks are defense in depth, not an OS sandbox for arbitrary code |
| R14 | Secret exposure through plans, subprocess diagnostics or audit downloads | High; private values remain mode-restricted; public reports must contain names and classifications only |
| R15 | Directory relocation collisions and original evidence reconstruction after a failed older audit | High; verify actual source/destination data and historical evidence, never infer data migration success from ENV checks |

Review must report affected source and line range, evidence, impact, CWE and CVSS where applicable, remediation and retest. Use IEC 62443-4-1 development practices and 4-2 technical requirements, OWASP ASVS for web/API, ISO 27001 A.8.25-A.8.32 and ISO 9001 release/change governance. IEC 62443-2-3 is relevant to the patch workflow; NIS2 Art.21 and CRA are applicability-dependent. This is a mapping of review scope, not a compliance determination.

## Release acceptance gates

- Agree upstream integration and baseline commit; use a source-only pull request.
- Run and pass Malcolm Black formatting, source-built Rust and Docker tests, dependency and license review, SBOM from actual images plus host runtime, Trivy/SAST/secret scanning.
- Run live Malcolm/Hedgehog acceptance tests, both installation profiles, 26.08.0 to 26.10.0 migration, nginx custom/legacy migration, uninterrupted sensor transfer during host upgrade, retry/rollback, config preservation, authorization and resource measurement. The local five-source-version matrix is configuration simulation evidence, not a live container or database migration test.
- Complete external white-box review and remediation/retest; owner approves license and vulnerability-reporting contact.
- Record source commit, reviewed base digest, lockfile, release digests, test results and sign-off; no production deployment before release authorization.

## Catalog execution review

Verify the complete dispatch chain retains administrator and origin validation before invoking the worker, uses the fixed installed script path, and drops to `malcolm` before Python starts. Python `-I` must exclude inherited `PYTHONPATH`, user-site imports and the working directory. Review the CLI action allowlist and the same catalog input/error handling used by the web route. This focused isolation change is not a redesign of the root HTTP service or the other management actions.

The local catalog regression uses an actual isolated subprocess and an in-memory HTTP-handler transport; it cannot establish systemd, `runuser`, nginx, certificate or browser behavior on the deployment host. Verify Refresh Releases from the installed 0.5.2 package after both a normal updater upgrade and a clean snapshot installation. Current results belong in `TEST-REPORT.md`; the retained [0.5.1 verification report](evidence/verification-0.5.1-report.md) records earlier evidence, not a substitute for current release checks.

## Migration review questions

The upstream YAML defines expected behavior; supported local customizations remain protected except for exact official transforms and retirements. Verify that empty strings, false/zero values and missing mappings are distinct; destinations present in examples follow native copy order; new keys/files receive verified values; removed-only files can be recreated from templates; and conflicts or unsupported syntax stop before application shutdown.

Review every input binding: backup digest, complete original ENV inventory, target templates and rules, reviewed source functions and complete source files, filesystem relocation state and plan format. A schema-1 audit must not be silently relabeled as schema 2. Existing evidence must be retained when an already running installation receives a replacement verification plan. Audit success must not mark an installation complete before runtime and Compose checks pass.

Review the isolated oracle separately from the pure model. It extracts approved source segments without importing release modules, drops inherited environment data, has bounded resources/runtime, and blocks filesystem escapes and subprocess/network operations. It uses real python-dotenv and ruamel.yaml semantics. Remaining risks include Python/dependency vulnerabilities, local privileged interference and OS-level isolation; the module explicitly makes no arbitrary-code sandbox claim.

Use the official tagged fixtures and the real 26.10.0 application asset as reproducible inputs. Exercise customized/non-default values as well as shipped defaults, mutations outside approved transforms, interrupted checkpoints, concurrent jobs and directory-data collisions. Reports must not include customer ENV values, secret hashes that enable guessing, parser exception text or inherited environment contents.
