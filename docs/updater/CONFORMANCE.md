# Malcolm developer conformance - 0.5.3 review candidate

The official Malcolm contribution guide is the controlling engineering convention. This is a standalone source candidate for external review. It is not an accepted upstream change or a certified product. The intended first integration baseline is Malcolm 26.10.0, subject to maintainer agreement. Exact public source fixtures and the actual installation asset were inspected; a complete upstream integration build and maintainer review were not performed.

## Official sources

- https://malcolm.fyi/docs/contributing-new-image.html - service directory, central Dockerfiles, normal/dev Compose, nginx and workflows.
- https://malcolm.fyi/docs/malcolm-config.html - runtime ENV settings under `config/` and native configure tooling.
- https://malcolm.fyi/docs/contributing-style.html - Black with line length 120 and no string normalization.
- https://malcolm.fyi/docs/contributing-guide-code-provenance.html - trusted inputs, pinning, checksum validation, source-only submissions and review.
- https://malcolm.fyi/docs/contributing-malcolm-test.html - local unit tests versus live `malcolm-test` system tests.
- https://malcolm.fyi/docs/contributing-release-prep.html - upstream release preparation.

| Requirement | Evidence in 0.5.3 | Status / remaining action |
|---|---|---|
| Service source directory | `updater/` | Present in candidate tree |
| Central Dockerfile | `Dockerfiles/updater.Dockerfile` | Recipe present; source/container build not executed here |
| Normal/dev Compose | `updater/compose/` | Separate project retained for availability; upstream lifecycle exception needs maintainer agreement |
| User-facing nginx route | `/updater/`, Unix socket, no TCP 8449 | Existing compatibility implementation retained; native nginx source integration pending |
| Transfer listener | TCP 8448 with mTLS | Availability exception; actual network and authorization controls require deployment review |
| Native configuration convention | Native ENV under `config/`; official rules/templates | Configuration plan plus native comparison and exact audits added; live qualification pending |
| Migration compatibility | Tagged fixtures and actual 26.10.0 ZIP evidence | Known target semantics reviewed; changed native code is blocked pending review |
| Local settings and security migrations | Schema-2 plan, bounded convergence, full expected-variable audit | Regression tested; no hardcoded exemption for all secret changes |
| Catalog command identity | Absolute installed script, Python `-I -B`, `runuser -u malcolm` | CLI/handler regression coverage; live installed-service validation still required |
| Formatting | Black120, skip string normalization; immutable fixture exclusion | Formatter available; executed results are in the test report |
| Source-only submission | Separate source archive; no ELF or container image | Enforced by compatibility packaging inventory |
| Build provenance | Baseline/source hashes, immutable binary/config/layer checks | Explicit compatibility reuse; no new compilation claimed |
| Source build | Locked Cargo and digest-required Rust base | Recipe present; independent build and base approval still required |
| Test location | `updater/tests`, `tools/tests` in standalone candidate | Map unit tests to upstream `shared/tests` during integration; live tests belong in Malcolm-Test |
| Live system tests | Acceptance test procedure | Docker/live Malcolm/Hedgehog tests not executed in preparation environment |
| Dependencies and scans | Lockfile inventory; test dependency versions | Actual image/host SBOM, vulnerability and license review still required |
| CI and release workflow | Candidate GitHub workflow | Publishing disabled; upstream integration not run |
| Release traceability | Numbered full packages, source archive, both checksum inventories and provenance | Standalone patch installers excluded; external approval remains required |
| Independent approval | Review scope and evidence dossier | External review and senior maintainer sign-off pending |

## Integration boundary

Do not replace Malcolm's top-level Compose files with the independent updater definitions. Agree the base commit and availability exception with maintainers, then integrate the service source and central Dockerfile. Normal Malcolm shutdown must leave the updater transfer service alive. The nginx source should declare the management route without a dependency that prevents Malcolm starting when updater is absent. Integrate configuration defaults and validation with native configure tooling and retain `MALCOLM_PROFILE`.

The compatibility implementation still generates a managed nginx configuration from the deployed image and uses read-only host Python runtime mounts. The root web service and its session/auth code are retained review subjects. These are explicit architectural differences, not proof of native upstream integration.

ISO 9001 release/change traceability, ISO/IEC 27001 secure development and change control, IEC 62443 development/patch practices, and applicable NIS2 measures can use the recorded inputs, tests, rollback evidence and approvals. This evidence supports an organizational review; it does not determine legal applicability or certify conformance.
