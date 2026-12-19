# Security review (0.9.0)

Scope: the changes from `v0.7.17` to `dev-0.9.0` (new features and clean-up), plus findings about existing
code that came up during the review. Method: reading of the trust boundaries below, bandit and pip-audit
(see QUALITY_BASELINE.md and QUALITY_FINAL.md), characterisation tests of the root helper, signatures,
firewall allow-list and installer, and independent review agents (REVIEW_SUMMARY.md). This is an
engineering review, not an audit or a certification.

## Trust boundaries and what 0.9.0 changes

| Boundary | Before | 0.9.0 |
|---|---|---|
| Browser → web backend (`webserver.py`) | Administrator session for every write; same-origin `Origin` plus `X-Updater` header; 10 sign-in attempts a minute | Unchanged. New write commands `release-grant-install` and `start 13` require the administrator session like the others. |
| Web backend → bridge (`webbridge.py`, installation user) | Command list per request; decision log | `auto-install` is internal: it is in neither `READ` nor `WRITE`, so HTTP cannot call it; webserver.py runs it once a minute, outside the bridge lock (S9). Each automatic step is logged with user `automatic` and the id of the administrator's decision. |
| Signing of install jobs (`install_jobs.publish_job`, Ed25519 release key) | Signed when the administrator approves the installation after SHA-256 confirmation | The same function signs, now also automatically, and only when: the combined approval is current (same manifest and expiry as the download approval, not expired; checked again under the Hedgehog's lock), the sender's SHA-256 receipt exists and matches Hedgehog, release and approval (the same check as *Approve installation*), the Hedgehog is inside its install window, and the Docker space check passes. Once a job signed during the approval has an outcome, nothing is signed again automatically. Revocation archives the combined approval and an unstarted job. |
| Hedgehog agent (`sensor_agent.py`) | Accepts a job only after signature and binding checks | Unchanged checks. `agent_wire.unseal` now reports a signature that does not verify as `ValueError` instead of openssl's `CalledProcessError`; both end the run before anything is installed (fail closed). |
| Malcolm installation (job 13) | Install only when READY TO INSTALL | *Prepare & install* uses the same gate after preparation and the same installation, including the configuration audit that stops it on FAILED. |
| Root helper (`privhelper.py`) | SO_PEERCRED, fixed operations | Unchanged (comments only). |

No change to the transfer protocol (ALPN `malcolm-updater/2` and the variant for 0.7.16 clients), the signed
manifest and install-job formats, state files, configuration keys or CLI arguments. The transfer tests
with 0.7.16 and 0.7.17 clients pass.

## Findings

### S1. Sessions of the management UI do not expire (existing, since 0.6.0)

`webserver.login` stores a new session with expiry `float("inf")`: a session lasts until sign-out or a
restart of the web backend. A browser left signed in keeps administrator access. **Recommendation:** an
idle timeout (for example 30 minutes, renewed on use) and an absolute lifetime. Not changed in this
round: it changes behaviour that operators rely on, and needs its own decision. A comment at the line now
states the lifetime. **Decided:** a per-user inactivity timeout (default 30 minutes) and an absolute
lifetime of 12 hours, both enforced by the server, are planned for 0.9.1.

### S2. A refused caller of the root helper may see a connection reset (existing, informational)

The helper checks SO_PEERCRED before it reads the request. A refused caller that has already sent its
request can get a TCP-style reset instead of the JSON refusal, because the helper closes with unread data
in the socket buffer. Both outcomes are a refusal; nothing is executed (pinned in
`test_090_characterisation`). No change needed; noted so a reset in a client log is not mistaken for a
helper crash.

### S3. python-dotenv 1.0.1: PYSEC-2026-2270 (dependency, not affected)

The advisory concerns `set_key()` and `unset_key()`, which follow symbolic links when they rewrite a
`.env` file. The updater only reads with `dotenv_values()` and `dotenv.parser.parse_stream()`
(`config_migration.py`, `application.py`, `migration_native.py`) and never calls the affected functions.
The package comes from the distribution (`python3-dotenv`); update it with the distribution.
ruamel.yaml 0.17.21: no known advisory.

### S4. Revoked-files archive keeps only one of two files with the same name (existing, low)

On *Remove Hedgehog*, the approval `approvals/<fp>.json` and the agent record `agents/<fp>.json` are both
moved into the same archive folder under the name `<fp>.json`; the second move replaces the first, so the
archived copy of the approval is lost. The decision log still records the approval. Pinned in
`test_090_release_web`. **Recommendation:** archive per source folder. Not changed (behaviour change).

### S5. Signature check error type (deliberate change in 0.9.0)

See the table above. The characterisation test and `test_pull_agent` expect the new `ValueError`; the
agent's handling is unchanged (no caller caught either type; the run ends with an error).

### S6. Bandit medium findings (existing, reviewed)

- `urlopen` (B310) in `release.py`, `fleet.py`, `install_jobs.py`, `registry_builder.py`: fixed `https`
  URLs of GitHub and GHCR, or a local cache path; no user-supplied scheme.
- `exec` (B102) in `migration_native.py`: runs Malcolm's own migration code from the target release,
  after its source files were bound by SHA-256 during planning (`verify_bindings`). Intentional.
- Bind to all interfaces (B104) in `lifecycle.py`: a table that maps a wildcard listen address to the
  loopback address used to probe it; nothing binds to it.

### S7. Errors that were swallowed (fixed in 0.9.0, logging only)

A silent-failure review found failures that left no trace: TLS errors on joining treated as a closed
window, a corrupt agent record silently dropping a sensor's firewall rule, warnings of successful
periodic runs never reaching the journal. They are now logged; the fallback behaviour is unchanged
(commit "Error handling: log failures that were swallowed").

### S8. Download & install: two signing flaws found in review (fixed before release)

The independent review of 0.9.0 found that the automatic path could sign a second installation after
a failed one (when the first job was signed by the administrator or just before a crash), and could
sign under a download-only approval given while the pass was running. Both are fixed and tested
(CODE_REVIEW.md, commit 0f2c840). The Hedgehog's own checks (signature, binding, expiry,
anti-rollback) were not affected, and a signed job still needed the administrator's earlier
*Download & install* decision for that release.

### S9. Automatic installation held the bridge lock during network I/O (fixed before release)

Found by the security, architecture and code reviews. Signing may fetch the current version's ZIP from
GitHub; under the global bridge lock the UI could not act for up to 30 s a minute while GitHub was
unreachable (availability, not integrity: nothing was signed without the checks). `auto-install` now
runs outside the bridge lock, takes the manifest lock (shared, as the sender: catalogue deletion is
refused meanwhile) and then the Hedgehog lock, in the sender's order, so no new lock-order deadlock is
possible. Fetch and subprocess failures hold the installation with the reason instead of failing every
minute. Decision-log lines written outside the bridge lock are single fsynced appends.

### S10. What the automatic path relies on (design, documented)

- **The SHA-256 receipt.** Malcolm writes it when the authenticated Hedgehog (client certificate) reports
  `staged` with the manifest's SHA-256. In *Download & install* the installation is then signed
  without an administrator looking at the receipt; with *Approve installation* an administrator does.
  The administrator's earlier decision covers both steps for that Hedgehog and release, and the
  Hedgehog still verifies the signature, the binding, the expiry and anti-rollback before installing.
- **Re-signing until the approval ends.** A held installation is tried again each pass until the
  approval expires (the administrator chooses the validity, at most 8760 h) or is revoked. A job that
  existed when the approval was given (`before`) and fails ends the automatic path like any other
  outcome; nothing is retried after an outcome.
- **No human pause in job 13.** *Prepare & install* installs as soon as the release is READY TO INSTALL;
  the separate buttons remain for those who want to read the plan first. The configuration audit still
  stops the installation on FAILED.

### S11. Error texts in logs (reviewed, low)

`storage_web` (archive protection, inventory) and the held reasons show the text of file and network
errors. These contain paths and
URLs of the updater's own files and GitHub, no credentials; the decision log and journal are readable by
the installation user and administrators only.

### S12. Global sign-in rate limit can lock out the administrator (existing, low)

The limit of 10 attempts a minute counts all clients together, because every request arrives through
Malcolm's nginx. Someone who passes nginx's authentication can keep the administrator from signing in
by failing repeatedly (denial of service, no access). **Recommendation:** count per account, or per the
address nginx forwards. Not changed (behaviour change).

### S13. Fixed Malcolm path in `install_jobs` (existing, low)

`install_jobs` finds the installation user for the cache lookup from `/home/malcolm/Malcolm` instead of
the configured Malcolm root. On a host with another root, signing an installation job fails with an
error (the automatic path holds it with the reason); nothing is signed wrongly. **Recommendation:** use the configured root. Not changed in this round.
