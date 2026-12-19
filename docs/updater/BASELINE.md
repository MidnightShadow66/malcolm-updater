# Updater 0.5.2 changes against updater 0.5.0

The baseline archive is `malcolm-updater-0.5.0-otap-linux-amd64.tar.gz`, SHA-256 `a14f1f800f4ba603ec27d5de507e03413b9bdb05a3ad93f94cad3fac8cf79df7`. Its external digest and all 97 internal checksum entries were verified. The 0.5.0 archive itself reused the 0.4.18 Hotfix 2 Rust executable and image config/layer; both 0.5.1 and this 0.5.2 release preserve that binary lineage explicitly.

## Retained 0.5.1 configuration changes

- Correct the configuration migration expectation and audit path, particularly official empty-string transforms and security-default removal.
- Model native file/variable operations, new defaults, required files, repeated passes and relocation evidence. Reject unsupported rules, cycles, ambiguous values and stale source/backup bindings.
- Compare the deterministic plan with reviewed native Malcolm functions executed on private copies. Native Malcolm remains the executor on the actual installation.
- Preserve secret-free reports, original evidence and supported custom values. Do not restore an unsafe value over an official migration result.
- Extend local migration, version/profile, parser, provenance and packaging tests. Public fixtures are exact upstream sources; they are not user data.
- Preserve the distinct configuration, runtime and full-installation verification paths, including limited historical recovery that cannot approve an undocumented old migration.

## Changes in 0.5.2

- Replace the working-directory-dependent `python -c` catalog import with an absolute `release.py web-catalog` CLI invocation under Python `-I -B`.
- Retain the unprivileged `malcolm` worker and existing authentication/origin gates; ignore inherited Python search-path settings for this catalog operation.
- Record deterministic 0755 public-code directories in complete packages, and clear obsolete generated script bytecode after verifying package checksums during installation.
- Include focused CLI and HTTP-route regressions, and deliver product version 0.5.2 as a complete numbered package. The 0.5.0 input, binary/config/layer pins and transfer protocol remain the compatibility baseline.
- Preserve the 0.5.1 migration evidence separately and record current verification in the current test report. Package provenance identifies the actual source archive and inherited binary; it does not claim a fresh compilation.

## Retained architecture

Management remains `/updater/` through Malcolm nginx on HTTPS 443 to a restricted Unix socket. The independent transfer Compose project and `malcolm-updater-1` retain their existing lifecycle. Transfer uses mTLS on 8448. The direct 8449 management listener stays retired. Existing theme, compact UI, compression-toggle and log controls remain part of the baseline. Detection Content remains removed.

The privileged host management service, custom session implementation and host runtime mounts remain review items. This release does not implement a FastAPI rewrite or full privilege separation. It does not rebuild the Rust agent or prove source-to-binary reproducibility.

## Evidence boundaries

Source fixtures and the verified actual 26.10.0 installation ZIP establish migration input provenance. Local regressions establish modeled behavior on synthetic/default fixtures. They do not prove a live upgrade on the user's system, PostgreSQL/Valkey data migration correctness, or uninterrupted active sensor downloads. Those require the documented test environment checks and external review.
