# Compliance notes (0.9.0)

These notes map engineering evidence in this repository to four frameworks: ISO 9001:2015,
ISO/IEC 27001:2022, IEC 62443-4-1:2018 and NIS2 (Directive (EU) 2022/2555) Article 21. **They do not
claim conformity** with any of them. No audit, assessment or certification was done, and conformity
cannot follow from code analysis: three of the four frameworks concern an organisation's management
system or development process, and NIS2 places obligations on entities, not on products. What a
product can do is supply evidence for, or support, the measures an organisation takes. The tables say
where that evidence is and where it is missing.

Clause and control identifiers were checked against the sources named at the end. Where only a
secondary source was available, this is marked.

## Evidence used throughout

| Ref | Evidence | Where |
|---|---|---|
| E1 | Least privilege: services run as the installation user; root only in a helper with a fixed set of validated operations, callers checked with SO_PEERCRED | `updater/scripts/privhelper.py`, `test_090_characterisation.py` |
| E2 | Ed25519-signed release manifests and install jobs, verified on the Hedgehog before anything is installed; anti-rollback on the offered version | `install_jobs.py`, `agent_wire.py`, `source/src/main.rs`, `source/src/client.rs`, `test_pull_agent.py`, `test_090.py` |
| E3 | TLS 1.3 between Malcolm and Hedgehogs; a client certificate is required for everything except the enrollment requests; enrollment confirmed with an 8-digit code | `policy_server.py`, `enrollment_code.py`, `test_0710.py`, `test_0715.py` |
| E4 | Integrity of transfers: SHA-256 per chunk and of the whole archive; receipts | `policy_server.py`, `source/tests/transfer.py` |
| E5 | Explicit administrator decisions for download and installation, in a decision log the application only appends to (fsynced), with user and time; automatic steps refer to the decision they carry out | `webbridge.py` (`record`), `auto_install.py`, `release_web.py` |
| E6 | Web UI: one administrator account (scrypt), CSRF protection (same-origin `Origin` plus custom header), a sign-in rate limit, no external text through `innerHTML` | `webserver.py`, `web/app.js`, `test_0417.py`, `test_0418.py` |
| E7 | Firewall: only enrolled sources reach the sender | `firewall.py`, `access.py` |
| E8 | Build in a pinned image (by digest) with locked dependencies; build provenance in the package; SBOM of the source dependencies | `tools/build-release.sh`, `tools/package.py`, `docs/updater/BUILD.md`, `docs/updater/source-dependencies.cdx.json` |
| E9 | Tests and formatting check on every change (`tools/check.sh`); transfer tests with the previous client; static analysis and dependency audit for this release | `tools/check.sh`, `docs/review/QUALITY_BASELINE.md`, `docs/review/QUALITY_FINAL.md` |
| E10 | Independent reviews, security review with open findings, refactor plan and outcome | `docs/review/CODE_REVIEW.md`, `SECURITY_REVIEW.md`, `REFACTOR_PLAN.md`, `REVIEW_SUMMARY.md` |
| E11 | Version history and operating documentation per release | `updater/CHANGELOG.md`, `updater/references/OPERATIONS.md`, `docs/updater/TEST-REPORT.md`, `docs/updater/functional-overview.md` |

## ISO 9001:2015

A quality management standard for organisations. The repository can show how changes were controlled
and verified, not that a quality management system exists.

| Clause | What the repository shows | Gap |
|---|---|---|
| 7.5.3 Control of documented information | Documents under version control (git), versioned per release (E11) | No document approval or distribution process recorded |
| 8.3.3 Design and development inputs (unconfirmed title) | Requirements recorded per release in CHANGELOG and OPERATIONS (E11) | The assignments themselves are not kept in the repository |
| 8.3.4 Design and development controls (unconfirmed title) | Reviews and verification per release (E9, E10), test report (E11) | Validation on the test environment is done by the operator and recorded outside the repository |
| 8.3.5 Design and development outputs | Package with provenance and checksum (E8), operations guide (E11) | — |
| 8.3.6 Design and development changes | Small commits, one logical change each; characterisation tests before restructuring (E9, E10) | No formal change approval record beyond the commit history |
| 8.5.6 Control of changes | Every update of Malcolm or a Hedgehog needs an administrator decision, logged (E5) | — |
| 9.1 Monitoring, measurement, analysis and evaluation (unconfirmed title) | Quality measurements before and after (QUALITY_BASELINE, QUALITY_FINAL) | Measured per release, not continuously |
| 10.2 Nonconformity and corrective action | Review findings with their handling (CODE_REVIEW, SECURITY_REVIEW) | No separate nonconformity register |

## ISO/IEC 27001:2022, Annex A

An information security management system standard. The controls below are those the product helps an
organisation implement, or that describe how the product was developed.

| Control | What the repository shows | Gap |
|---|---|---|
| 5.21 Managing information security in the ICT supply chain | Pinned build image, locked Rust dependencies, SBOM, two Python packages from the distribution (E8); dependency audit (SECURITY_REVIEW S3) | No continuous vulnerability monitoring of dependencies |
| 5.37 Documented operating procedures | Operations guide with separate Malcolm and Hedgehog procedures (E11) | — |
| 8.2 Privileged access rights | Root limited to the helper (E1); administrator session for every change (E6) | One shared administrator account; no per-person accounts |
| 8.3 Information access restriction | Without a session the UI shows only a reduced status (E6) | — |
| 8.4 Access to source code | Git history | Repository access control is outside the product |
| 8.5 Secure authentication | scrypt password, rate limit, CSRF protection (E6); certificate authentication of Hedgehogs (E3) | Sessions do not expire (SECURITY_REVIEW S1; planned for 0.9.1); no multi-factor authentication of its own (Malcolm's nginx authentication comes first) |
| 8.8 Management of technical vulnerabilities | Security review and dependency audit per release (E10) | No published vulnerability disclosure process for the updater itself |
| 8.9 Configuration management | Configuration migration with audit and checksums; settings in one state directory | — |
| 8.15 Logging | Decision log (E5) and service journal; failures that were swallowed are now logged | Decision log protected by file permissions only, not chained or signed |
| 8.16 Monitoring activities | Status in the UI: clock drift, transfer and installation states | No alerting to an external system |
| 8.20 Networks security | Firewall allow-list per enrolled sensor (E7); TLS 1.3 (E3) | — |
| 8.24 Use of cryptography | Ed25519 signatures, TLS 1.3, SHA-256, scrypt (E2, E3, E4, E6) | Key rotation procedure not documented |
| 8.25 Secure development life cycle | Reviews, characterisation tests and static analysis per release (E9, E10) | Not a documented, organisation-wide life cycle |
| 8.28 Secure coding | Project coding rules applied (no broad `except` without re-raise, no `innerHTML` for external text, no `unsafe` in Rust, clippy and Black clean) | The rules are kept in a local instruction file, not in the repository |
| 8.29 Security testing in development and acceptance | Security-relevant unit tests (E1, E2, E6), transfer tests (E4), test instructions for the test environment | No penetration test |
| 8.32 Change management | Administrator decisions for every update (E5); small reviewed commits | — |

## IEC 62443-4-1:2018

Requirements for the secure product development life cycle of a supplier. Practices and requirement
titles were confirmed from the official table of contents; the normative text was not consulted.

| Practice / requirement | What the repository shows | Gap |
|---|---|---|
| SM, Security management — SM-6 File integrity | Package checksum and provenance (E8); signed manifests and jobs (E2) | The release package is checksummed, not signed |
| SR, Specification of security requirements — SR-2 Threat model | Trust boundaries in SECURITY_REVIEW | No formal threat model document |
| SD, Secure by design — SD-1 Secure design principles, SD-2 Defense in depth design | Least privilege (E1); signatures, TLS and firewall in layers (E2, E3, E7); fail-closed checks | Design principles not written down as such |
| SI, Secure implementation — SI-1 Security implementation review, SI-2 Secure coding standards | Independent security and code reviews (E10); coding rules (see 8.28) | Coding standard not in the repository |
| SVV, Security verification and validation testing — SVV-1 Security requirements testing, SVV-2 Threat mitigation testing, SVV-3 Vulnerability testing, SVV-4 Penetration testing | Tests of refusals, signatures, peer credentials and CSRF (E9); bandit and pip-audit (QUALITY_FINAL) | No fuzzing; no penetration test (SVV-4) |
| DM, Management of security-related issues | Findings recorded with status (SECURITY_REVIEW) | No intake and handling process for reported vulnerabilities |
| SUM, Security update management — SUM-2 Security update documentation, SUM-4 Security update delivery | Each release documented (E11) and delivered as one checksummed package with provenance (E8) | No separate security advisories |
| SG, Security guidelines — SG-1 Product defense in depth | Operations guide: privileges, firewall, time, installation as root only via `su -` (E11) | No dedicated hardening guide |

## NIS2, Article 21(2)

Obligations of essential and important entities. The updater can support some of an entity's measures.

| Measure | How the product can support it | Gap |
|---|---|---|
| (a) risk analysis and information system security policies | Security review with trust boundaries and open findings (E10) | The entity's own risk analysis |
| (b) incident handling | Decision log and journal for reconstruction (E5) | No incident reporting functions |
| (c) business continuity, backup management, disaster recovery, crisis management | Installation stops on a failed configuration audit; existing state kept on upgrade | The updater makes no backups; the operations guide requires a VM snapshot first |
| (d) supply chain security | Signed releases, pinned build, SBOM (E2, E8) | — |
| (e) security in acquisition, development and maintenance, including vulnerability handling and disclosure | Reviews and tests per release (E9, E10) | No vulnerability disclosure policy for the updater |
| (f) assessing the effectiveness of cybersecurity risk-management measures | Quality and security measurements per release | — |
| (g) basic cyber hygiene and cybersecurity training | — | Outside the product |
| (h) cryptography and, where appropriate, encryption | E2, E3, E4 | Key rotation not documented |
| (i) human resources security, access control policies, asset management | Administrator role for changes; inventory of Hedgehogs and versions | One shared administrator account |
| (j) multi-factor or continuous authentication | Behind Malcolm's own nginx authentication | No multi-factor authentication of its own |

## Sources for the identifiers

- ISO 9001:2015: secondary sources only (the standard is not publicly available). 7.5.3, 8.3.5, 8.3.6,
  8.5.6, 10.2 and 10.3 were confirmed there; the titles of 8.3.3, 8.3.4 and 9.1 were not.
- ISO/IEC 27001:2022 Annex A: secondary (published annex A control lists); all numbers and titles used
  here matched.
- IEC 62443-4-1:2018: the official IEC sample of the table of contents (practices, clauses and
  requirement titles).
- NIS2 Article 21(2): a reproduction of the Official Journal text (OJ L 333, 27.12.2022); check against
  EUR-Lex before quoting.
