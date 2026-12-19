# Malcolm Update Management (updater 0.9.0)

0.9.0, run on the development host (Ubuntu 24.04, Python 3.12.3, Node.js 18.19.1, Black 24.10.0) and
in `rust:1.93.0-bookworm@sha256:d0a4aa3ca2e1088ac0c81690914a0d810f2eee188197034edf366ed010a2b382`
(rustfmt 1.8.0, clippy 0.1.93):

- `./tools/check.sh`: Black clean; 452 Python tests OK (5 skipped: 3 need root, 1 Bubblewrap, 1 a
  packaged image); 8 packaging tests OK; all JavaScript tests PASS; shell syntax OK.
- `cargo fmt --check` clean; `cargo clippy --locked --all-targets -D warnings` clean; `cargo test
  --locked`: 2 passed. The download client is unchanged apart from comments (still 0.4.0).
- `source/tests/transfer.py`: 33 tests OK, with the 0.7.16 sender (`git archive f0a1aa2`) and a 0.7.16
  client built from that commit for the mixed-version tests. The protocol is unchanged.
- New for 0.9.0:
  - `test_090.py`: Download & install with real files and locks: never signed before the SHA-256
    receipt or outside the install window; held for Docker space with one log line; revocation before
    and after signing; expiry; no automatic retry after an outcome, also for a job the administrator
    signed or one signed before a crash; an approval changed while signing signs nothing; a receipt for
    another release is refused; one failing Hedgehog does not stop the others; state only in files;
    a job signed for real (Ed25519) passes the Hedgehog agent's own checks. Bulk approval with skipped
    Hedgehogs and their reasons. Prepare & install stopping during preparation and during the
    installation, with the decision log. `auto-install` not reachable over HTTP. Periodic tasks
    surviving failures and timeouts. The header version equals `updater/VERSION`. After the second
    review: the automatic pass runs without the bridge lock; fetch failures and a deleted release are
    held with their reason and logged once; an unreadable combined approval keeps the Hedgehog's row;
    Prepare & install logs its decision only when the job starts and reports an unexpected error as an
    error; a repeated warning reaches the journal once.
  - `test_090_ui.js`: Download & install buttons and captions, Revoke while an installation is
    pending, bulk selection, the theme menu (keyboard, Esc, outside click, stored choice), tab order.
  - Characterisation tests written before the clean-up: `test_090_characterisation.py` (root helper
    over a real socket, firewall allow-list, signatures, uninstaller), `test_090_webbridge.py` (each
    command), `test_090_release_web.py`, `test_090_release_status.py` and
    `test_090_config_migration.py` (golden masters), `test_090_setup.py` (installer core with a real
    PKI).
- Intermittent, existing: `test_0417.test_unix_socket_and_authentication` sometimes fails with a broken
  pipe, under pytest and under `check.sh` (the server refuses a wrong Origin without reading the body).
  A rerun passes. See `docs/review/QUALITY_FINAL.md`; the fix is planned for 0.9.1.
- `check.sh` was also run on every commit from v0.7.17 to the release commit in a separate worktree;
  each passed, apart from the race above.

Not yet run in a live test environment. Measurements and reviews: `docs/review/`.

# Malcolm Updater 0.7.17

0.7.17, run on the development host (Ubuntu 24.04, Python 3.12.3, Node.js 18.19.1, Black 24.10.0) and
in `rust:1.93.0-bookworm@sha256:d0a4aa3ca2e1088ac0c81690914a0d810f2eee188197034edf366ed010a2b382`:

- `./tools/check.sh`: Black clean; 358 Python tests OK (5 skipped: 3 need root, 1 Bubblewrap, 1 a
  packaged image); 8 packaging tests OK; all JavaScript tests PASS; shell syntax OK.
- `cargo test --locked --offline`: 2 passed; `cargo build` without warnings.
- `source/tests/transfer.py`: 33 tests OK, with the 0.7.16 sender (`git archive f0a1aa2`) and a 0.7.16
  client built from that commit for the mixed-version tests.
- New in `transfer.py` (a relay in front of the sender counts connections and can cut one):
  - poll, five chunks and the staging report over 1 connection; the sender reads requests until the
    client closes;
  - all four pairs: 0.7.17 client with 0.7.16 sender (7 connections, no `client_retry`, no reconnect),
    0.7.16 client with 0.7.17 sender (7 connections), 0.7.16 with 0.7.16, and 0.7.17 with 0.7.17 (1);
  - the Python agent (no ALPN) and a client offering another ALPN name get protocol 1: one request
    per connection, bare replies;
  - a connection cut in the second 4 MiB chunk of a 10 MiB release: one silent `reconnect`, no
    `client_retry`, 2 connections, archive verified;
  - a 256 KiB release prepared as before 0.7.17 downloads over 1 connection;
  - pause `window`: `retry_after` matches the next window start (within 2 s); the client logs one
    `transfer_paused`, no `client_retry`, and the download starts once the window opens. With the
    window three days away: one pause of 3600 s and nothing else;
  - pause `limit` (900 s) after the daily cap, `busy` (5 s) while another connection of the sensor holds
    the slot, and the empty reply for protocol 1;
  - window rate 2 kbit/s for 26 s: no read timeout, no reconnect (fails with the old 8 KiB blocks);
  - an approval expiring mid-chunk ends the connection at once (without the fix the client waited
    for the read timeout).
- New `test_0717.py`: Prepare Hedgehog Release and `catalog.py package` give 4 MiB chunks;
  `next_window_start` (overnight window, next week, none); block size at low rates; pause and data
  replies per protocol.
- Resume and pause tests (`-k resume -k pause -k window -k dropped`, 7 tests) 5 times in a row: all OK.
- Throughput with netem on loopback in a container network namespace (25 ms each way = 50 ms RTT,
  20 Mbit/s, MTU 1500; unprivileged user namespaces are blocked on this host, so `tc` ran in a
  container with `NET_ADMIN`; TCP-LP not available there, default congestion control), 200 MB
  release, release builds of both clients:

  | Client and sender | Chunks | Connections | Time | Throughput |
  |---|---|---|---|---|
  | 0.7.16 + 0.7.16 | 256 KiB | one per request (765 counted) | 377 s | 4.3 Mbit/s |
  | 0.7.17 + 0.7.17 | 4 MiB | 1 | 97 s | 16.6 Mbit/s |

  Through the counting relay (each packet crosses netem twice: 100 ms RTT, the 20 Mbit/s shared by
  both legs): 0.7.16 3.1 Mbit/s with 765 connections, 0.7.17 with 256 KiB chunks 4.6 Mbit/s and 1
  connection, 0.7.17 with 4 MiB 8.8 Mbit/s and 1 connection. No `client_retry` in any run.

Not tested here: installation on the test VMs, a real 4G link, TCP-LP on a shaped link, and
geostationary satellite latency. See the 0.7.17 test instructions.

## Malcolm Updater 0.7.16

0.7.16, run on the development host (Ubuntu 24.04, Python 3.12.3, Node.js 18.19.1, Black 24.10.0) and
in `rust:1.93.0-bookworm@sha256:d0a4aa3ca2e1088ac0c81690914a0d810f2eee188197034edf366ed010a2b382`:

- `./tools/check.sh`: Black clean; 353 Python tests OK (5 skipped: 3 need root, 1 Bubblewrap, 1 a
  packaged image); 8 packaging tests OK; all JavaScript tests PASS; shell syntax OK.
- `cargo test --locked --offline`: 2 passed; `cargo build` without warnings.
- `source/tests/transfer.py` against `policy_server.py` and the new client: 21 tests OK.
- New: `test_0716.py` (installer adds `lp` to the allowed list and keeps the existing entries, idempotent;
  without the module no file is written; uninstall removes the files and `lp`, tolerates a module in
  use and leaves the default algorithm alone; the warning appears for profiles in use with *yield to
  other traffic*, also for a Hedgehog's own policy, and disappears once `lp` is allowed; the retired
  client keys and `budget.json` are removed and other lines kept; the sender logs a refused TCP-LP once
  and still sets DSCP) and `test_0716_ui.js` (warning in Malcolm's checks and on the cards concerned,
  gone when TCP-LP is available).
- `transfer.py`: rate and resume use the sender's pacing; the client ignores the retired keys; the
  binary refuses `MALCOLM_PROFILE=malcolm`; the quota rollover test went with `budget.json`.
- Build check: 0.7.15 rebuilt from commit `19084f3` with the new tools. Header, member order and
  metadata, and all files are identical to the released 0.7.15 except those derived from the binary
  (0.7.15 was compiled with a local rustc 1.97.0): `updater.tar`, `IMAGE-ID`, `LAYER-ID`,
  `BUILD-PROVENANCE.json` and their `SHA256SUMS` lines. `image.py` packs the released 0.7.15 binary
  byte for byte into the released image; two builds of one commit give the same binary.

Not tested here: installation on the test VMs, TCP-LP on a real link (`ss -ti` showing `lp`), and a
reboot of Malcolm with the new sysctl file. See the 0.7.16 test instructions.

## Malcolm Updater 0.7.15

0.7.15: `test_0715.py` (built-in profiles carry their link type; a profile keeps its type, also "none"; a
Hedgehog's own policy drops it; unknown types refused; overrides from before 0.7.15 keep the built-in
icon; one icon per type; no per-Hedgehog link left; the installer accepts a Hedgehog that is still
joining) and the UI tests (no download button before the first report).

## Malcolm Updater 0.7.14

0.7.14: `test_0714.py` (join with a stack that never ran: version from the Compose file; sender stores a
missing version; download and installation refused; agent reports once and asks for no job; link
types stored, cleared, forgotten, audited, one icon per type) and `test_0714_ui.js` (no download or
install button while the stack is down). Found on a test Hedgehog (`Cannot determine a single running Malcolm
version` after joining through the join window).

## Malcolm Updater 0.7.13

0.7.13: `test_0710.py` JoinWindowTests (verification number computed with `OPENSSL_CONF` pointing to a
missing file, as in the transfer container; the old call exits 1 there; the agent keeps asking after a
closed connection or refused port). Found in the test environment from the sender log (`request_failed … openssl req
-pubkey`) and the Hedgehog journal (`Incomplete frame header`).

## Malcolm Updater 0.7.12

0.7.12: `test_0710.py` NtpRepairTests (block ends with `tos minsane N` after the default tos line, test environment
configuration; Malcolm rewrites a lost block and leaves a current one alone; a Hedgehog brings an old
block up to date and rewrites a lost one from `ntp.json`), `test_070_privileges` block content updated,
`test_0710_ui.js` target release label.

## Malcolm Updater 0.7.11

0.7.11 regression tests: `test_0711_install_run.py` (verify-only accepts the embedded package and refuses
a damaged one; unknown or incomplete options are refused; only the two placeholders; no backup path).
Role detection was checked as root in the build sandbox with a stub package: Malcolm with and without
`--ntp/--timezone` (install.sh and install-web.sh), `--join` on Malcolm refused, a new Hedgehog refused
without `--join` and joined with it, options with `--join` refused, a joined Hedgehog upgraded without
install-web.sh, two installations require `--root`.

## Malcolm Updater 0.7.10

0.7.10 regression tests:

- `test_0710.py`: groups (no file = no groups; create/rename/delete with validation; tri-state bulk
  assign; several groups per Hedgehog; removal drops membership), the audit keeps decisions but never
  registration codes, the decisions log order, Malcolm's clock (zone, abbreviation, offset), the
  `--join` alias next to `--enroll-profile` in `install.sh`, and uninstall (ntpsec block and disabled
  lines undone or the original restored, only labelled UFW rules deleted, refusal without root/--yes).
- `test_0710_ui.js`: a failed installation counts under Failed only; Low disk uses the installer
  estimate (test-environment figures 28.2/26.9 GiB); clock drift and offline filters.
- `test_072_management.py`: approval check against the installer estimate with the test-environment figures.
- `test_pull_agent.py`: the installer's reason travels from the agent (output parsed, result file) to the
  sender's stored result.
- UI smoke test (jsdom, outside the repository): header clock, drift line, chips, join row and badge,
  Add dialog with code preview and NAT address, groups create/filter/bulk tri-state assign, decisions
  log, Settings with firewall and profiles; no script errors.

## Malcolm Updater 0.7.9

0.7.9: `test_071_policy` covers progress recorded from served chunks (written, throttled, last chunk capped
at the archive size).

## Malcolm Updater 0.7.8

0.7.8 fixes a sender self-deadlock. `source/tests/transfer.py` now runs with `settings.json` (11 of 21 fail on
0.7.7, all pass on 0.7.8); `test_071_policy` adds a direct admission test with a timeout.

## Malcolm Updater 0.7.7

0.7.7: `test_077_sensor_ui.js` covers download eligibility of installed sensors (older version yes; same
version, failed installation or no target no) and the drawer without cap meters.

## Malcolm Updater 0.7.6

0.7.6 fixes the Settings form after a reload. `test_076_settings_ui.js` checks that startup and sign-in
load the full form on #settings, that Save refuses before the form is loaded, and that a loaded form saves
the stored NTP servers.

## Malcolm Updater 0.7.5

0.7.5 fixes the Malcolm update preflight for the host-network sender. `test_070_privileges`
(LifecycleTests) covers the probed endpoints for host network, wildcard and published ports, and a real
listener.

## Malcolm Updater 0.7.4

0.7.4 moves ntpsec/time zone changes out of the confined helper. `test_070_privileges` covers the
queue, the host service applying and removing it, and the path unit; `test_072_management` covers saving
the uplink without touching time settings and the 50 % default.

## Malcolm Updater 0.7.3

0.7.3 adds the built-in 4G/5G and Satellite profiles; `test_072_management` covers their defaults,
override with a percent-encoded file name, reset, and resolution by the sender without files.

## Malcolm Updater 0.7.2

0.7.2 fixes the helper socket directory mode found in the test environment (EACCES for the installation user); a unit-file
regression test checks that the directory is traversable. All suites below re-run and pass.

## Malcolm Updater 0.7.1

0.7.1 fixes test feedback on 0.7.0 (storage run-as, compression settings location, settings resilience,
trust profile in the UI, layout). Same test scope as below; the compression persistence test now covers
the owner-based location and the 0.6.x fallback, and the UI smoke test covers the trust profile and
settings errors.

## Malcolm Updater 0.7.0

Executed for this source-review (Python 3.13, Black 24.10.0, ruamel.yaml 0.19.1, python-dotenv 1.2.2,
Node.js, rustc 1.97.0, jsdom only for the developer UI smoke test outside the repository):

- `./tools/check.sh`: exit 0. `updater/tests`: 304 Python tests OK (3 skipped); `tools/tests` OK; 4/4 JavaScript regressions.
- New unit tests: `test_070_privileges` (run-as rules, UFW reconcile incl. in-place adoption of the
  manual rule, foreign rules untouched, rejection of other ports/broad sources/bad labels, ntpsec
  block write/replace/undo and option injection, helper role limits), `test_071_policy` (overnight
  windows, daylight saving, install vs download windows, % rates, 90% caps with overhead, billing day,
  per-window volume, 0.6 conversion), `test_072_management` (real temporary PKI: code preview, NAT
  address override, signed enrollment, firewall rules incl. NTP, enrollment window, announced request
  approval, profiles and assignment, disk-space checks).
- `updater/source/tests/transfer.py` against the Rust client and the Python sender: 21 tests OK, including
  announce only during an open window and from its networks, download paused outside the download
  window, and status reports recording address, disk and clock offset.
- UI: the full page in jsdom against a mocked backend (sign-in, paging, bulk approval with a skipped
  sensor, drawer, windows editor, enrollment preview with NAT address, pending requests, profiles,
  settings save): no script errors.

Not executed here: systemd units, the privileged helper against a real UFW/ntpsec/tc, `docker load`,
and the two-VM acceptance upgrade from 0.6.1 including firewall adoption and enrollment of a new sensor.

## Malcolm Updater 0.6.1

Fix for staging receipt convergence. Transfer agent 0.2.1 is rebuilt from source;
this release must not reuse the 0.5.7 binary.

Executed for this source-review (Python 3.13, Black 24.10.0, ruamel.yaml 0.19.1,
python-dotenv 1.2.2, Node.js, rustc 1.97.0 local build with `--locked`):

- `updater/tests`: 281 tests, OK (3 skipped). `tools/tests`: 8 tests, OK. JavaScript regressions: 4/4. Shell syntax: OK.
- `updater/source/tests/transfer.py` against the local Rust client and `scripts/policy_server.py`: 18 tests, OK.
  New cases: receipt reply lost before ack; Malcolm restore loses receipt while the sensor keeps state;
  new enrollment identity with kept download state; repeat report does not rewrite an existing receipt;
  revoked approval is not reported again. All of them also assert that no chunk is downloaded again.
- Baseline 0.6.0 with the new tests: restore and new-identity cases FAIL (reproduced); the other cases pass.
- Mutation check: disabling the sender's existing-receipt guard makes the repeat-report test fail.
- `./tools/check.sh`: exit 0. The 0.6.0 tree failed Black 24.10.0 on 12 files, which blocked `tools/build-release.sh`.
  A separate formatting-only commit applies Black 24.10.0 (AST-equivalence checked by Black); fixtures are untouched.
  `pyproject.toml` now pins `required-version = "24.10.0"`, because Black 26.x formats differently.

Package build: the transfer binary is compiled from this source with a local rustc 1.97.0 toolchain
(`RUSTFLAGS='-C target-feature=+crt-static' cargo build --locked --release --target x86_64-unknown-linux-gnu`),
static-pie, bit-identical on rebuild. The transfer tests above ran against that exact binary. The image is
assembled by `scripts/image.py`. See `BUILD-PROVENANCE.json` (`mode: source-build-local-toolchain`).

Not executed here: the build in the digest-pinned `rust:1.93.0-bookworm` image (`tools/build-release.sh`;
the toolchain download was not reachable), `docker load` of the image, and the two-VM acceptance upgrade test,
including a real Malcolm snapshot restore.

## Malcolm Updater 0.6.0

This release reuses the 0.5.7 Rust download binary and image contents. The
Hedgehog management timer and enrollment service use the packaged Python code.

Test coverage includes registration format and expiry, signed-install job tamper
detection, one-time start, revoked approval, receipt reporting after revocation,
ZIP download resume, unauthenticated enrollment response retrieval and
certificate enforcement for transfer, plus the existing transfer regressions.

A full offline Docker upgrade across two installed VMs, certificate renewal
and 500-device capacity are not qualified by these tests.
