# Contribution requirements

Malcolm's official contributor guidance takes precedence over local conventions. Before an upstream submission, agree the target Malcolm tag/commit and independent updater lifecycle with maintainers. See `docs/updater/CONFORMANCE.md` for links, implemented controls and remaining work.

1. Keep changes small, traceable and associated with reviewed requirements. Separate formatting-only commits from functional changes.
2. Format Python using `python3 -m black --line-length 120 --skip-string-normalization updater tools` and use `./tools/check.sh` to enforce formatting and run local tests. Do not bypass a failing gate.
3. Keep `Cargo.lock` in version control. Review new dependencies, origin, checksums, licenses and vulnerabilities before approving updates. The build requires a reviewed digest-pinned official Rust image; no automatic mutable-tag fallback.
4. Submit source, not binaries, credentials, local configuration, customer data or generated distribution packages. Keep the compatibility release separate from review source.
5. Add regression tests for all behavior changes, run real transfer and Malcolm/Hedgehog system tests, preserve supported configuration and demonstrate transfer continuity.
6. Record verification evidence, residual risk and approvals. Do not represent a source candidate as approved upstream or certified. External review findings require remediation and retest before release.

Keep the public upstream fixtures byte-exact. The Black configuration excludes `updater/tests/fixtures/upstream/` because those files are independently hashed evidence, not updater-authored code. Record the formatter version and the complete review-gate result in `docs/updater/TEST-REPORT.md`. The source-only archive remains an external-review candidate; local test success is not upstream acceptance.

## Numbered full releases

Deliver every deployable correction as a new numbered full release with the normal installers, a matching source-review archive, complete internal checksum inventories, external SHA-256 files, changelog, test report and build provenance. Do not distribute standalone patch installers or require users to edit installed Python files. An update from an earlier supported updater version and a clean installation must use the same complete release package. Preserve historical changelog entries and distinguish reused binary provenance from a newly compiled build. Do not relabel an existing archive or change its content without issuing a new version.
