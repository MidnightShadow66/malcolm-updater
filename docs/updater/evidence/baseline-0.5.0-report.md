# 0.5.0 verification evidence

Base distribution: 0.4.18 Hotfix 2. External checksum and all internal checksums of the base verified before changes. The compatibility package changes the version/tag, retains the static agent binary and image config/layer digests, and includes the source/build/review material. No production system was accessed.

| Verification | Result |
|---|---|
| Existing Python regressions on packaged compatibility runtime | 127/127 passed |
| Source-only Python discovery | 126 passed; 1 expected skip (packaged image required) |
| JavaScript Node-based tests | 18/18 passed |
| Real sender/client process tests, ephemeral mTLS PKI and previous Rust agent | 12/12 passed |
| Local real nginx HTTPS/Unix socket/auth fixture | Passed (included in Python count) |
| Python AST syntax, JavaScript and shell syntax, YAML/TOML parsing | Passed |
| Mutable Rust base reference rejection | Passed |
| Cargo.lock dependency inventory | 66 locked registry packages, extracted; not vulnerability or license verified |
| Black style check | Not run: formatter unavailable; installation/download attempt unsuccessful |
| Docker build, new Rust compilation and Rust unit tests | Not run: Docker and Rust toolchain unavailable |
| Upstream source integration and native system tests | Not run |
| Actual image/host SBOM, Trivy/SAST/secret and license scans | Not run |
| Live Malcolm/Hedgehog upgrade, actual nginx image, LDAP/Keycloak, browser and resource measurements | Not run |
| Independent source code review and approval | Not performed |

157 passed runtime regression/process test cases (127 Python + 18 JavaScript + 12 process). The source-only run repeats most of the same Python cases and is not included in the total. The nginx fixture tests Basic authentication, not the live upstream image. Process tests use the active Python sender and previously built Rust client. These results do not prove source-to-binary reproducibility, security conformity, or production fitness.

The new build gate refuses to proceed without the Malcolm Black check and a reviewed digest-pinned base. Complete all remaining review/release gates in REVIEW.md before upstream or production acceptance.

The package assembler was additionally exercised with the known inherited binary in an isolated disposable fixture (not a source compile); generated external/internal checksums passed, as did repeated packaged regression and process tests. The fixture package is not distributed.
