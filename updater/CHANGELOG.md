## 0.9.1 - Fixes from a field upgrade; no NTP rules per Hedgehog

- Changed: the updater no longer opens UDP 123 per Hedgehog. Malcolm's firewall already allows NTP.
  Rules labelled `malcolm-updater:ntp:<name>` from earlier versions are removed at the next firewall
  update; other UDP 123 rules are left alone.
- Fixed: a Malcolm upgrade kept configuration templates (`config/*.env.example`) that the target
  release no longer ships, because `rsync` never deletes. The migration's template inventory check then
  stopped the upgrade after Malcolm had been stopped. Those templates are now removed after the copy,
  each with a line in the output; settings (`*.env`) are never removed.
- Fixed: the updater called Compose without `-f docker-compose.yml`, so Compose also read
  `docker-compose.override.yml`. Malcolm's own scripts always pass `-f docker-compose.yml` and never
  read an override. An image pinned in an override therefore showed up in the updater's checks but not
  in what Malcolm started. Every Compose call for Malcolm's or a Hedgehog's stack now names the file,
  as Malcolm does (`application.compose`).
- New: preparing and installing a release name an override file in the Malcolm root
  (`docker-compose.override.yml` and its variants) with a note that it is not read, while Malcolm
  still runs.

## 0.9.0 - Malcolm Update Management: Download & install, Prepare & install

- New: **Download & install** for Hedgehogs, per Hedgehog and in bulk: one approval, with one
  validity, for the download and the installation. After the SHA-256 confirmation Malcolm signs the
  installation job by itself, with the checks of *Approve installation*, once the Hedgehog is inside its
  install window and has enough Docker space. Too little space holds it with the reason and both figures
  in the list and one line in the decision log; it continues when space is freed. Files that cannot be
  fetched, or a release removed from the catalogue, hold it the same way, with the reason. After a result
  (installed or failed) nothing is retried automatically. *Revoke* or a later *Approve download* ends
  it. Hedgehogs without the pull agent are skipped in bulk with a reason. The decision log records each
  automatic step as user `automatic` with the decision's id. Runs once a minute in the management
  backend (`webbridge.py auto-install`, not reachable over HTTP), outside the lock of the UI's commands.
- New: **Prepare & Install Malcolm** (job 13): prepares the release and, only when it is READY TO
  INSTALL, installs it at once. The installation's audit still stops it on FAILED; the job output and
  decision log say where the combined action stopped. The separate buttons stay.
- Changed: the interface is called **Malcolm Update Management**. Tabs: Malcolm, Hedgehogs, Storage,
  Settings, Activity. The theme moved from Settings to a menu under the user name (keyboard operable).
- Changed: `agent_wire.unseal` reports a signature that does not verify as `ValueError` instead of
  openssl's `CalledProcessError`; the agent still stops before installing.
- Changed: failures that were swallowed are now logged (TLS errors when joining, an unreadable agent
  record that closed a sensor's firewall rule, warnings of successful periodic runs, and others); the
  behaviour on failure is unchanged. A warning that repeats on every poll is written once.
- Clean-up without functional change: unused code removed (`application.py`, two legacy copies in
  `source/scripts`), the largest functions split after characterisation tests, comments corrected.
- Review reports in `docs/review/`. Download client unchanged (0.4.0); protocol, signed formats, state
  files, configuration keys and CLI arguments unchanged.

## 0.7.17 - One connection per poll, 4 MiB chunks, pauses that are not errors

- Changed: new Hedgehog releases (Prepare Hedgehog Release, `catalog.py package`) use 4 MiB chunks
  instead of 256 KiB. The size is in the signed manifest; releases prepared earlier keep working.
- Changed: a 0.7.17 Hedgehog sends the poll, every chunk and the staging report over one TLS connection
  per poll, request and reply in turn (no pipelining), instead of a new connection per chunk. A dropped
  connection, also mid-chunk, is reopened once without an error; the chunk restarts from the checkpoint.
  Per-chunk SHA-256, `sync_data` and the atomic offset are unchanged, as are TCP-LP and DSCP per
  connection.
- New: the sender answers "not now" with a pause, its reason (`window`, `limit`, `busy`) and
  `retry_after` (until the download window opens, at most 3600 s; 900 s at a data limit; 60 s when no
  slot is free). The client logs `transfer_paused` once per reason, waits `retry_after` (1-3600 s) and
  does not count it as an error: the error backoff no longer grows outside a window.
- Compatibility both ways through TLS ALPN `malcolm-updater/2`: 0.7.16 clients and the Python agent
  keep one request per connection and the empty "not now" reply; a 0.7.17 client works the old way
  against a 0.7.16 sender.
- Changed: the transfer slot (`max_transfers`) is held per connection, from the first chunk until the
  Hedgehog closes. Above the maximum Hedgehogs wait in turn (*busy*, every 60 s); a slow Hedgehog holds
  its slot longer. Data limits are reserved per chunk, so per 4 MiB for new releases.
- Fix: at window rates below about 3.3 kbit/s a paced 8 KiB block took longer than the client's 20 s
  read timeout. The sender now sends smaller blocks at low rates, about one every two seconds.
- Download client 0.4.0.

## 0.7.16 - One place for transfer limits; TCP-LP that works

- Fix: *yield to other traffic* had no effect. The sender runs without privileges and may only choose
  TCP-LP when the `tcp_lp` module is loaded and `lp` is in `net.ipv4.tcp_allowed_congestion_control`;
  on the test Malcolm neither was the case (`reno cubic`) and the refusal was silent. On Malcolm the installer
  now writes `/etc/modules-load.d/malcolm-updater.conf` and `/etc/sysctl.d/90-malcolm-updater.conf` (the
  current list plus `lp`) and applies both; without the module it writes neither and says so. The
  default congestion control is unchanged. `uninstall.sh` removes both files, takes `lp` out of the list
  and unloads the module when no connection uses it.
- New: while TCP-LP is not available and a profile in use has *yield to other traffic* on, the profile's
  card and the Malcolm tab show "TCP-LP is not available on this Malcolm; "yield to other traffic" has no
  effect. Reinstall the updater or load tcp_lp." It blocks nothing. The sender logs `tcp_lp_unavailable`
  once and continues with the default algorithm, as before.
- Changed: only Malcolm enforces transfer windows and limits. The download client (Rust, now 0.3.0) loses
  its own rate, byte budget and UTC window (`TRANSFER_BITS_PER_SECOND`, `BYTES_PER_HOUR`, `BYTES_PER_DAY`,
  `BYTES_PER_MONTH`, `TRANSFER_WINDOW_UTC`), which were off by default and not linked to the UI. The
  installer removes those keys from `config/updater-client.env` (other lines stay) and the client's
  `budget.json`. Resume, signature and SHA-256 checks, staging and receipts are unchanged.
- Removed: `host.rs`, the binary's unused Malcolm mode; `policy_server.py` has been the sender since
  0.7.0. The transfer tests start it directly.
- Build: `tools/build-release.sh` builds the client in the digest-pinned `rust:1.93.0-bookworm` image
  with plain `docker run` (only `cargo fetch` has network access) and `tools/package.py` makes
  `malcolm-updater-<version>-install.run` and its `.sha256`, with the source commit in
  `BUILD-PROVENANCE.json`. `SOURCE-SHA256SUMS` is gone: Git guards the source. The image tag follows
  `VERSION`.

## 0.7.15 - Link type belongs to the profile; still-joining Hedgehogs

- Changed: the link type and its icon are a property of the transfer profile, set in the profile editor
  (Settings → Transfer profiles). Hedgehogs show the icon of the profile they follow in the *Profile*
  column; the list filters by profile. The separate link type per Hedgehog of 0.7.14 (details panel,
  *Link* in the bulk bar, `host/links.json`) is removed; the installer deletes the file. A Hedgehog with
  its own windows and limits has no icon. Built-in *4G/5G* and *Satellite* carry their own type; an
  override saved before 0.7.15 keeps the built-in icon.
- A Hedgehog that has never reported shows *Joined · waiting for the Hedgehog to finish joining* instead
  of *ready for download*; download and installation are refused until it reports (found on a test Hedgehog).
- The installer updates a Hedgehog that started joining but has not finished (no `--join`, no new
  request); the new agent finishes joining in its next cycle. 0.7.14 refused with "has not joined yet".

## 0.7.14 - Joining before the Hedgehog stack runs; link type per Hedgehog

- Fix: a Hedgehog that joined before its stack had ever been started stopped with "Cannot determine a
  single running Malcolm version" and the agent repeated a traceback every cycle (found on a test Hedgehog). Joining now
  takes the release from the Compose file (`docker compose config --images`); the agent reports no
  version while no container runs, with one journal line per change ("Hedgehog stack not running").
- Malcolm shows *Joined · waiting for the Hedgehog stack* and "stack not running" in the list and the
  details panel. Approving a download or an installation is refused with "the Hedgehog stack is not
  running; start it on the Hedgehog first" until the Hedgehog reports a version again.
- New: link type per Hedgehog (LAN, Fibre, DSL/Cable, 4G/5G, Satellite, Radio link) with an icon in the
  list, a filter, the details panel and the bulk bar. Only a label; the profile still sets windows and
  limits. In the decisions log; stored in `host/links.json`; removed with the Hedgehog.

## 0.7.13 - Joining through the join window works

- Fix: a Hedgehog that asked to join while the join window was open never appeared (route B). The sender
  checks the request's verification number with `openssl req`, which refuses to run without an
  `openssl.cnf`, and the transfer container has none; every announcement failed
  (`request_failed … openssl req -pubkey`). It now runs with `-config /dev/null`. Joining with a pasted
  code (route A) is checked by the web service on the host and was not affected. Present since 0.7.0.
- Fix: the Hedgehog agent stopped with "Incomplete frame header" when Malcolm closed the connection
  without an answer; it now logs it and asks again in the next cycle.
- Fix: `uninstall.sh` listed `malcolm-updater-sensor.service` twice, failed on the second removal and
  skipped `systemctl daemon-reload`.
- Messages shown in the UI use "Hedgehog" and "join" (for example "Set the networks allowed to ask to join
  first (Settings → Joining)"); a successful open or close of the join window clears an earlier error.

## 0.7.12 - NTP synchronises with one or two servers; the NTP block repairs itself

- Fix: Malcolm never synchronised its clock. The default `ntp.conf` has `tos minclock 4 minsane 3`, so
  ntpsec waits for three agreeing servers; with one NTP server (192.0.2.123 in the test environment: reach 377, never
  selected) it never synchronises. The managed block now ends with `tos minsane N`, N = number of
  servers in the block (at most 3); being last in the file, it overrides the default.
- Fix: the managed block had disappeared from `ntp.conf` in the test environment (ntpsec ran with only an unreachable
  `ntp.pool.org`), and the updater wrote NTP only when Settings changed. Malcolm now compares the block
  with its settings at every host-fact refresh (Settings and the 60-second firewall check) and writes it
  again when it is missing or outdated; a Hedgehog does the same in each agent cycle with the servers it
  received when joining (stored in `client/private/ntp.json`; a Hedgehog that joined earlier keeps its
  current managed servers). ntpsec is restarted only when the block changes.
- Target release shows only the version; the start of the manifest ID is added only when the same
  version has been prepared more than once. The full ID is in the tooltip.

## 0.7.11 - One installer file for Malcolm and Hedgehog

- `malcolm-updater-<version>-install.run` is the only file needed: the same `bash …-install.run` installs
  and upgrades on Malcolm and upgrades a Hedgehog that has joined. The role comes from
  `config/process.env` under `/home/malcolm/Malcolm` or `/home/sensor/Malcolm` (`--root DIR` otherwise).
  A new Hedgehog joins once with `--join PROFILE`. 0.7.10 treated every run without `--join` as Malcolm,
  so a joined Hedgehog could not be upgraded with it.
- `--ntp`, `--ntp-replace` and `--timezone` are passed on to the installation (Malcolm, or a joined
  Hedgehog). Clear refusals: `--join` on Malcolm, options with `--join`, a Hedgehog that has not joined.
- No backup of `/opt/malcolm-updater` is made any more on upgrade.
- The installer header is now a template in the repository (`updater/install-run.sh.in`) instead of the
  0.6.0 header rewritten at build time.
- Delivery per version: the install.run and its `.sha256`; the source archive on request.

## 0.7.10 - Hedgehogs page from mockup v15, groups, join wording, uninstall

UI (display only; no protocol or state format changes except the additions below):

- Wording: "sensor" is "Hedgehog" and "enroll" is "join" in the UI (button **Join Hedgehog**, the
  **join window**, Settings → **Joining**, first station **Joined**). CLI `malcolm-updater-sensor`, the
  OS user `sensor`, API/state fields and UFW labels are unchanged. `install.sh` and `install.run` accept
  `--join PROFILE`; `--enroll-profile` stays as an alias.
- Header: Malcolm's own clock, 24-hour with zone abbreviation (`19:43 CET`), from the host zone, updated
  every 15 s; the tooltip gives zone and offset, a click opens Settings.
- Hedgehogs is one list: no sub-tabs or summary line; Target release and **+ Add Hedgehog** at the top;
  a collapsed row "N new Hedgehogs want to join · join window open, M min left" with the window control
  and Approve/Reject (hidden when the window is closed and nobody waits; the tab badge counts requests).
  The **Add a Hedgehog** dialog offers the registration code (editable Allow from), the join window and
  the installer command with the trust profile.
- Filters: All, Low disk, Clock drift (> 60 s), Needs approval, In progress, Installed, Failed or
  offline. A failed installation counts as Failed only (no longer also as Needs approval).
- Rows show group labels and "Clock +74 s off"; Version and Disk free are left-aligned. The details
  panel shows "clock in sync" or the offset and a Groups block.
- Settings now hold Firewall on TCP 8448 and Transfer profiles; the join window counts down live
  everywhere and closes by itself.
- Activity shows the operator decisions (approvals, joins, groups, settings), newest first.

Groups (new):

- Create, rename and delete groups (Groups button); assign per Hedgehog (details → Groups → Edit) or for
  a selection (bulk bar → Groups, tri-state: a dash leaves partial membership as it is). A Hedgehog can be
  in several groups; filter on a group or "No group". Stored in `host/groups.json` (missing file: no
  groups, so no migration). Removing a Hedgehog drops it from its groups. Every change is in the audit.

Fixes:

- Disk space: approving an installation now uses the installer's own estimate
  (max(8 GiB, 3× unpacked, 6× archive) + 10 GiB, read from the release archive in the catalogue). 0.7.9
  used max(8 GiB, 6× archive) + 10 GiB and let an installation start that the installer then stopped
  (test environment: needs 28.2 GiB, has 26.9 GiB). The list flags *Low disk* with both figures before approval.
- A failed installation shows the installer's reason ("Not enough free space at /var/lib/docker: needs
  28.2 GiB, has 26.9 GiB") instead of "see the sensor journal". The agent passes the installer output to
  the journal as before and sends a short reason with the result; Malcolm stores it with the result.
  Older agents send none and the UI falls back to the journal hint.

Uninstall (new): `uninstall.sh --yes` removes the updater from a Malcolm or Hedgehog host for a test
from scratch: units, containers, images, nginx route, labelled UFW rules, traffic shaping, the ntpsec
block (original file restored), files and state. Malcolm/Hedgehog themselves stay.

## 0.7.9 - Download progress in the UI

- Fix: a running download showed "Download approved · waiting for the sensor" and 0% until it finished. Progress was only recorded from a client checkpoint report that the sensor's client never sends. The sender now records it from the chunks it serves (at most every 5 seconds, and for the last chunk), so the Hedgehogs list shows the percentage and MB.

## 0.7.8 - Sender deadlock on the first chunk

- Fix: the sender hung on the first chunk request of a download and served nothing more; sensors saw read timeouts ("Resource temporarily unavailable") and stayed at "Download approved". The admission check read settings while holding the sender's lock, and reading settings takes that same non-reentrant lock. It only happens when `settings.json` exists, which is always the case once the Settings page has been opened, so the transfer tests (without that file) missed it. Present since 0.7.0. Found in the test environment from the sender's thread and lock state.
- The transfer tests now start the sender with a `settings.json`, as in production; with the old code 11 of 21 fail.

## 0.7.7 - Next update for an installed sensor

- Fix: "Approve download" was offered only to newly enrolled sensors, so a sensor that had completed an update could never receive the next one. An installed sensor is now eligible when it runs another version than the selected target release; changing the target re-evaluates the buttons. The backend already accepted the new approval.
- Fix: the sensor details showed "nullnull" when no daily or monthly cap was set.
- The details line of an installed sensor shows the running version instead of "· —".

## 0.7.6 - Settings form filled after a reload

- Fix: reloading the page on Settings (or signing in there) loaded only the firewall part, so the time, uplink and enrollment fields stayed empty. Saving that form sent no NTP servers and removed them from ntp.conf. Startup and sign-in now load the whole form when Settings is open.
- Save refuses, and reloads the form, until the form holds the stored values.
- Found in the test environment by inspecting the VMs over SSH; no backend or unit changes.

## 0.7.5 - Malcolm update preflight finds the host-network sender

- Fix: a Malcolm update stopped after loading the images with "Independent updater transfer port is not reachable". Since 0.7.0 the sender runs with `network_mode: host`, so Docker reports no port bindings and the preflight had nothing to probe. It now probes `UPDATER_LISTEN` from the container's environment for a host-network sender (a wildcard address on loopback), and the published binding for older releases.

## 0.7.4 - Saving Settings no longer fails on ntpsec

- Fix: saving Settings failed with "systemctl enable --now ntpsec.service ... exit status 1". The privileged helper runs without CAP_SYS_ADMIN, which systemd and timedated require of root D-Bus callers. The helper now queues time zone and ntpsec changes in `/run/malcolm-updater-priv/host-request.json`; the new `malcolm-updater-host.path` starts the root oneshot `malcolm-updater-host.service`, which applies them. The installer applies `--ntp`/`--timezone` directly, as before.
- Fix: saving re-applied NTP every time, so a time problem also blocked saving the uplink. Only a changed server list or "replace" setting now touches ntpsec, and only a changed time zone calls timedatectl.
- systemctl errors now include systemctl's own message.
- Uplink defaults: 50 % of the port speed, 32 simultaneous transfers. A stored value is kept.

## 0.7.3 - Built-in 4G/5G and Satellite profiles

- Next to *Always*, the profiles *4G/5G* (link capacity 150 Mbit/s) and *Satellite* (100 Mbit/s) are built in: always on for download and installation, no sensor caps. Percentage rates in these profiles refer to that capacity. Editing a built-in profile stores an override; "Reset" restores the default. The sender knows the built-ins without any file.
- Profile files use a percent-encoded name, so names with '/' such as 4G/5G are stored safely.

## 0.7.2 - Helper reachable for the installation user

- The privileged helper's runtime directory was created 0750 root:root, so the web backend (and the Hedgehog agent) got "Permission denied" on every helper call: Settings showed no time, firewall or port-speed status, and the firewall allow-list was not reconciled. The directory is now 0755; the socket (0660, root:<installation group>, SO_PEERCRED check) remains the access gate. Regression test added.

## 0.7.1 - test feedback on 0.7.0

- Storage: listing and deleting failed with "runuser: may not be used by non-root users"; the cache helper now uses the same run-as rule as the rest of the backend.
- Compression settings: saving failed as non-root; they now live in /var/lib/malcolm-updater/web/compression.json (owned by the installation user). The 0.6.x file in /etc/malcolm-updater is still read until the first save.
- Settings: one unavailable source (time, firewall, port speed) no longer empties the page; errors are shown at the top, and "Save settings" sits at the top of the page.
- Enrollment: the trust profile for a new Hedgehog is generated in the UI (Copy / Download) from the address the installer configured; no command on Malcolm is needed.
- Layout: wider page, Activity log twice as tall, scrollable runtime report and review output.

## 0.7.0 - Privilege separation, managed firewall and time, enrollment by code or window, transfer windows, new UI

**Privileges**
- Only the new `malcolm-updater-priv` helper runs as root (UFW for TCP 8448/UDP 123, the ntpsec block, time zone, optional `tc`). It accepts requests from root and the installation user only (SO_PEERCRED), with a fixed operation list and per-argument validation; systemd hardening.
- The management backend (`malcolm-updater-web`, replacing the root-run `malcolm-updater-proxy`) and the Hedgehog agent run as the installation user with systemd hardening. `sudo` is no longer used anywhere (`runuser` only when an operator starts a tool as root). The transfer container runs as PUID:PGID; `/var/lib/malcolm-updater` is handed to the installation user on upgrade.

**Firewall and network**
- TCP 8448 is default-deny; the allow-list follows the enrolled sensors and an open enrollment window and is reconciled every minute. Only `malcolm-updater:`-labelled UFW rules are changed; a manual rule for an enrolled sensor's address is adopted in place.
- The Malcolm sender runs in the host network (`network_mode: host`): real sensor addresses, UFW filters it directly (Docker runs with iptables disabled), low-priority TCP (TCP-LP) and DSCP CS1 apply to the sensor link.

**Enrollment**
- `HH2.` registration codes carry the sensor's address and an 8-digit verification number derived from its key; `HH1.` codes stay valid. The address can be changed before enrolling (NAT) and later per sensor.
- The Hedgehog stores the code in `/var/lib/malcolm-updater/client/registration.txt`; `malcolm-updater-sensor code` shows it; a login reminder appears while enrollment is pending.
- Optional enrollment window: sensors in configured networks announce themselves and appear as pending requests for approval or rejection.

**Time**
- Installer options `--ntp`, `--ntp-replace`, `--timezone`; a managed block in `/etc/ntpsec/ntp.conf`; Settings → Time. Sensors get Malcolm first, then the same servers. All times and windows use Malcolm's time zone.
- Sensors report their clock; offsets over 60 s are shown.

**Windows and limits (policy schema 2)**
- Any number of download and install windows per sensor or profile (days, HH:MM–HH:MM in Malcolm's zone, overnight allowed), rate in kbit/s or % of link capacity, MB per window, per day and per month with a start day. Caps stop at 90% and include protocol overhead. Profile *Always* is the default. 0.6 policies are converted on read.
- Installations start only inside an install window. Malcolm's uplink: share in % of the port or a set capacity, fair split between transfers, maximum simultaneous transfers, optional traffic shaping. Link capacity per sensor is estimated passively from transfers.

**Storage**
- Sensors report free space for Docker images and downloads; approvals skip sensors with too little space (same estimate as the installer's preflight).
- After a verified installation the sensor removes images older than the previous version (rollback kept by default) and, by default, the downloaded archive; INSTALLED_VERSION of the download client is updated. Malcolm stops offering an installed release.

**Interface**
- New layout: Malcolm first; Hedgehogs with Sensors (search, filters, paging 10-100, select all matching, bulk approve download/installation/revoke/profile/windows), Enrollment (code with preview, pending requests, firewall state) and Transfer profiles; Activity; Storage; Settings (time, uplink, enrollment, compression, theme). A pop-up editor with a weekly overview edits windows and limits.

**Protocol and compatibility**
- New sender operations `announce` and extended `agent_status`; the Rust client is unchanged (agent 0.2.1). A 0.6.x sensor works with a 0.7.0 Malcolm.

## 0.6.1 - Staging receipt convergence

- Fix: a Hedgehog that had already staged and acknowledged a release never reported it again. After a Malcolm restore to an earlier snapshot, or after re-enrollment with a new certificate, Malcolm stayed on "Download approved / Waiting for receipt" and Approve Installation was unavailable without deleting sensor state.
- The Rust download client (agent 0.2.1) now re-reports a staged archive on each poll while Malcolm still offers that approved manifest. `receipt-ack` only records the completed local full-archive check; the archive is not downloaded or hashed again. The installer still verifies the SHA-256 before use.
- The Malcolm sender keeps an existing receipt with the same manifest, SHA-256, fingerprint and sensor unchanged and logs `sensor_staged` only for a new or changed receipt. A revoked or expired approval still receives no report.
- Protocol, state layout and package format are unchanged. A 0.6.0 sender and a 0.6.1 client interoperate; the restore case is resolved only once the sensor runs the 0.6.1 client.
- Apply Black 24.10.0 formatting (no functional change) and pin that Black version in `pyproject.toml`, so `tools/check.sh` and therefore `tools/build-release.sh` pass again.
- This release requires a source-built transfer binary. Do not repackage the inherited 0.5.7 binary as 0.6.1.

## 0.6.0 - Hedgehog pull enrollment and installation

- Register a fresh Hedgehog with a single pasted code and a pre-provisioned Malcolm trust profile.
- Pull signed install approvals and release assets over the existing outbound TCP 8448 connection. Install locally as the Hedgehog installation user.
- Add operator actions to revoke approval and remove sensors. Retain the SSH workflow for previously enrolled legacy sensors.

## 0.5.7 - Hedgehog installer output

- Suppress successful Compose startup progress on Hedgehog and skip absent legacy activation units. Show Compose diagnostics on failure.

## 0.5.6 - Installer cleanup

- Skip absent legacy feed units during bootstrap. Retain cleanup for installed units.
- Omit routine port and UFW reminders from web installation output.

## 0.5.5 - Storage protection

- Allow deletion of the active release download archive independently of its Docker images. Preserve rollback archives, rollback images and sensor catalogue protections.

## 0.5.4 - Automatic isolated migration validation

- Detect migration capabilities from official release files independently of the selected version number.
- Validate changed native functions and helpers automatically with Bubblewrap and a disposable configuration copy.
- Retain configuration rule verification, exact plan binding and installation approval.
- Package the existing transfer binary and image contents with the new release tag.

## 0.5.3 - Malcolm upgrade preflight

- Support hash-reviewed pre-26.10 native configuration semantics for target releases. Verify each predicted pass against isolated native migration. Retain the block on unknown migration code, divergent results and unsafe skipped mappings.
- For host preparation, validate the application ZIPs, staged Compose and configuration migration before image transfer or GHCR archive creation. Recheck the same reviewed plan before marking a release ready.
- Persist the blocking preflight reason in release status. Keep the underlying cause in the job output and omit redundant raw command arguments from the web failure summary.
- Reuse the pinned transfer image config, layer and executable from 0.5.2. The package uses the tag `malcolm-updater:0.5.3-local`.

## 0.5.2 - Release catalog entrypoint

- Clear generated Python bytecode under the installed updater scripts after checksum verification, so normalized release timestamps cannot retain same-sized code from an earlier version.
- Execute the release catalog through the absolute installed `scripts/release.py web-catalog` entrypoint with Python `-I -B`. Remove the `python -c` import that depended on the working directory being present on Python's module search path.
- Retain the `runuser -u malcolm` privilege drop and existing administrator/origin checks. Inherited `PYTHONSAFEPATH` and injected `PYTHONPATH` entries no longer affect catalog module resolution.
- Record deterministic permissions for known distribution directories and preserve archived code modes during extraction, so a restrictive installer umask does not make the catalog script inaccessible to `malcolm`. Private runtime state and credentials are not recursively relaxed.
- Add focused CLI and HTTP-route regression coverage for unrelated working directories, safe-path mode, shadow modules, invalid actions and unauthorized requests. Executed results and remaining live checks are recorded in the test report.
- Ship a complete numbered release, including the configuration migration and verification mechanism introduced in 0.5.1. Use the normal full-package installers for both existing and clean installations; no standalone patch installer is distributed.
- Retag the inherited compatibility image as `malcolm-updater:0.5.2-local`. Keep the exact verified 0.5.0 Rust executable, image config and layer; no new Rust compilation or container build is claimed.

## 0.5.1 - Configuration migration and verification

- Honor official empty-string mappings, including replacement of the legacy Arkime WISE PIN. Do not restore values that an official security migration removes or transforms.
- Model native file renames, copy order, source-template fallback, mapped values, retired assignments, required ENV files and added defaults. Verify every expected assignment and detect unexpected files or variables instead of accepting an unverified additional-variable count.
- Bind schema-2 plans to the original backup, release rules, templates and native source files. Reject stale schema-1 plans and unexplained changes. Preserve original evidence when generating a replacement plan for an already running installation.
- Detect migration convergence within a fixed pass bound; reject cycles and unknown schemas before application shutdown. Compare all planned states with hash-reviewed native functions on an isolated configuration copy, without production paths, Docker access or network operations.
- Track official filesystem relocation preconditions and postconditions. Block ambiguous collisions and incomplete relocation instead of silently reporting success.
- Add public tagged fixtures, actual 26.10.0 release-asset provenance, migration regressions and version/profile tests. Keep upstream fixtures byte-exact and exclude them from automatic formatting.
- Add reproducible compatibility packaging with full baseline checksum verification. Reuse the exact 0.5.0 Rust executable, image config and layer; change only the image tag to 0.5.1-local. No new Rust compilation or container build is claimed.

## 0.5.0 - Source review and compatibility candidate

- Base: checksum-verified 0.4.18 Hotfix 2. Preserve active runtime behavior, migration protection, independent transfer projects, Unix socket management, themes and hidden compression controls.
- Separate the source submission from generated deployment archives; place the container recipe in `Dockerfiles/updater.Dockerfile`.
- Add source-build wrapper, digest-pinned base input, locked Cargo dependency fetch, offline compile and test, and distribution packaging with explicit provenance.
- Document Malcolm contribution alignment, upstream integration deviations, architecture, trust boundaries, known security risks and review gates.
- Add Malcolm Black configuration and a mandatory formatting gate. Formatting was not run in the current environment; a review candidate is not an upstream-ready submission.
- The compatibility package reuses the previous static transfer binary. Do not treat it as a new verified source build.

## 0.4.18

- Retire the direct management TCP 8449 listener. Restore a single externally reachable management URL via Malcolm nginx `/updater/` on HTTPS 443 and a group-restricted Unix socket; retain existing updater account and TLS/mTLS transfer state.
- Rebuild the managed nginx route from the new local target image during Malcolm upgrade, after image loading and before shutdown. Preserve managed Compose bindings, retain unrelated local settings and block custom/unknown nginx layouts. Recreate only nginx-proxy during web installer execution; verify the socket and refresh its worker group after the web-driven upgrade.
- Add HEAD support, bounded Unix socket request concurrency, authenticated status/target caching and invalidation on management writes. Poll every 30 seconds when idle, 5 seconds during jobs, open decisions or reconnection; re-arm when activity changes. Do not load hidden compression settings until expanded.
- Document manual removal of the exact obsolete UFW 8449 rule after checking that `/updater/` works. Do not modify firewall rules automatically or change transfer port 8448.
- Retag unchanged transfer image to 0.4.18-local; retain independent Compose projects, themes, release cache, configuration preservation and no Detection Content.

## 0.4.17

- Replace text-only Compose merging with conservative semantic three-way merging; retain local settings and official migration changes, verify staged and post-start configuration.
- Restore original supported same-file ENV assignments if unexpectedly modified by native migration, without overriding official transformations. Redact values in audit output.
- Add independent authenticated HTTPS management on TCP 8449 with a separate certificate, default loopback binding, and optional explicit management IPv4 binding.
- Protect updater lifecycle across Malcolm stop/start and catalogue files against active transfer deletion with shared locks; display active chunk transfers and increase sender CPU share.
- Remove detection-content UI, API, worker, activation scripts and timers. Retain prior data and native settings.
- Compact UI; browser-persistent Light, Dark Blue and Dark Green themes; collapsible compression settings. Preserve Copy Log and fixed-height scroll.
- Retag unchanged Rust image to 0.4.17-local. Existing Compose projects and enrollment remain.

## 0.4.16

- Add Copy Log to Progress & Status, with clipboard fallback and accessible confirmation.
- Use a fixed 22rem scrollable log area. Follow new output when at the bottom; preserve the scroll offset when reviewing earlier output.
- Avoid rewriting unchanged log text. Keep the existing server-side log history and access controls.
- Retag the unchanged transfer container to 0.4.16-local.

## 0.4.15

- Add persistent administrator-managed Fast, Balanced, Maximum and Custom XZ profiles.
- Default to XZ level 3, up to 75% of available logical CPUs; account for CPU affinity, visible cgroup v2 quotas and available memory. Lower XZ CPU priority.
- Stream Docker save through the compressor without a second tar file; report average input/output MiB/s, provisional ratio, compressor CPU usage and requested resource limits.
- Use parallel XZ decoding for integrity and pinned-config archive verification; preserve all existing checksum, layout and storage gates.
- Retain existing verified archives, fixed container names, installation recovery and transfer format. Retag the unchanged transfer container to 0.4.15-local.
- Add 11 regression tests including real XZ subprocess round trips, corrupted archives and producer/storage failure paths. Live Malcolm and browser tests remain pending.

## 0.4.14

- Translate remaining updater-owned CLI diagnostics, configuration reports, content statuses, operator menus and documentation to English.
- Explicit primary container name `malcolm-updater-1` in both Compose profiles; distinct Hedgehog content container `malcolm-updater-content-1`.
- Keep existing Compose projects and service identifiers for upgrade compatibility. No state or enrollment reset.
- Add clean installation, certificate enrollment and acceptance instructions in the operations guide.
- Retag the existing transfer image without changing its config or binary layer.
- Existing stored reports and upstream output are not translated. Live Compose and browser tests remain acceptance requirements.

## 0.4.13

- Repair updater-specific ENV ownership and mode during setup and web installation; reject other permission errors before stopping Malcolm.
- Native quiet startup; verify expected Compose services, local image IDs, target version, and healthchecks with configurable timeout and grace periods.
- Persistent runtime checkpoints and reports; Verify Installation and checkpoint-gated Retry Start & Verify.
- Logstash pipeline/API checks and authenticated OpenSearch cluster and read-only index checks; event counters and NetBox probe reported separately.
- Replace terminal answer/interrupt controls with authenticated, one-time modal decisions and audit records. Unexpected prompts fail closed.
- Preserve last known output and automatically reconnect after transient proxy loss; disable duplicate job submissions; align Refresh Releases.
- English web UI and primary upgrade messages; legacy diagnostics and documentation are not fully translated.
- Retag existing transfer container; no Rust binary changes. Local regression tests only; Acceptance runtime and browser verification remain required.

## 0.4.12

- Resolve independent local ports and upstream stop_grace_period insertions only after conservative semantic three-way validation. Genuine or unrecognized conflicts remain blocked.
- Host preparation downloads/verifies the active-version ZIP and checks Compose before marking a new release ready; preserve conflict reports.
- Report updater-owned ENV separately, without removing them from backups or migration protection.
- Existing readiness records must be prepared again; full migration and runtime checks still occur during installation.

## 0.4.11

- Native Zeek/STIX refresh before export; mandatory TLS, configurable lookback, expiry and updater interval.
- Reject missing, empty, unchanged and invalid indicator files.
- Persistent snapshot state, last attempt/success and indicator count. Preserve prior snapshot on failure.
- Administrator-only MISP/TAXII list management with backup; no automatic source changes.
- Repair GitHub cache ownership and permissions during both host installers.
- 60 local regression tests; no live Docker/Zeek/Hedgehog test.

# Malcolm Updater 0.4.10

- GitHub metadata: persistent per-installation-user cache (TTL 3600 seconds), shared by catalog and release preparation.
- Respect API rate-limit reset and Retry-After; exponential secondary-limit backoff.
- Preserve last complete catalog on GitHub failures, display stale status and timestamp. Never use stale metadata to resolve a new installation.
- Remove redundant root-side release resolution; latest is resolved under the worker account.
- Clear API errors, no traceback in release catalog; disable refresh button during request and preserve selection.
- No change to transfer protocol, existing release checksums or archive readiness.

# Malcolm Updater 0.4.9
- Persistent per-version/profile preparation state, GHCR image counts, compressed bytes, average output rate, elapsed time and free release storage.
- READY TO INSTALL is recorded only after archive and application ZIP checks and release plan persistence. Missing/changed files invalidate readiness. Existing 0.4.8 archives require preparation again; verified cache can be reused.
- Web install button and backend require explicit prepared version. Installation still performs existing full checks, baseline retrieval and migration checks. No change to sensor approval protocol.
- Interrupted tasks are shown as interrupted when no web worker session is active. No automatic rollback or retentive cleanup added.
# Malcolm Updater 0.4.8

- Support Docker containerd image stores exposing platform manifest digest as image ID. Require exact manifest descriptor, repository digest and linux/amd64. Preserve classic config digest validation and archive config verification.
- Eight additional regression tests including reported Docker 29.5.3 response.

# Malcolm Updater 0.4.7

- GHCR fallback for releases without official AMD64 archive assets, using digest-pinned Linux/AMD64 manifests and a locally generated archive.
- Compose-driven target image selection; conflicting local tags rejected rather than overwritten.
- Runtime/cache capacity checks, streaming compression, archive configuration verification and provenance.
- Existing official archives and signed Hedgehog transport preserved.
- Releases UI indicates archive versus GHCR check required; Storage shows local archive origin and supports removal of unprotected future image tags.
- Completed Docker layers can be reused on retry; no guaranteed byte-level resume.
- See GHCR.md for limitations and acceptance tests.

# Malcolm Updater 0.4.6

Base: supplied 0.4.4 Linux amd64 package, verified against its original SHA256SUMS.

## Changes
- Integrated the supplied `herstel-compose-044.py` three-way Compose merge repair directly into `scripts/application.py`. Managed nginx mounts are preserved; conflicting local changes abort in staging.
- Release resolver accepts timestamp/hash-based amd64 names and version-based amd64 names, including split archives; excludes arm64, rejects ambiguous or missing parts and missing SHA-256 metadata. Legacy sensor filenames receive a protocol-compatible local distribution alias without changing content.
- Separate **Prepare Malcolm Release** action allows caching a selected release without installing it, including older versions. Installation still requires a newer release.
- Web administrator session has no fixed 900-second lifetime. Browser reload retains the tab session; logout or backend restart revokes the server token. Broken pipes in POST handling do not trigger a second reply.
- Explicit browser approval includes confirmation that a VM backup is available. The updater skips its redundant final Y/N and optional reconfiguration questions for approved jobs. CLI behavior is unchanged. Sensor selection, SSH authentication and upstream scripts may still require interaction.
- Conservative release/runtime capacity checks and Docker image loading before the monitoring stack stops. Checks for required existing-service image tags and a free-space reserve after loading. Configuration backup and merge remain pre-stop.
- Storage inventory, optional dedicated mounted release cache, manual release/archive cleanup, unused older image cleanup and unreferenced sensor catalog cleanup in the web interface. Protection for active/rollback versions and referenced sensor releases; no generic prune. Cache hardlinks counted once. Audit and persistent final job state stored separately under `/home/.malcolm-updater-state`.
- Package, browser label, user agent and Docker image tag use 0.4.6; the original Rust transfer binary and image layer are unchanged. New SHA256SUMS.

## Limits / not implemented
- This is a test candidate, not a production-qualified release. Docker/Compose upgrades, browser integration, real release download and external mount behavior are not tested against a live Malcolm installation here.
- Runtime estimates are deliberately conservative; not exact image-layer growth predictions. The containerd directory check covers the standard `/var/lib/containerd` location. A custom runtime root needs separate capacity validation.
- Retention count is a manual target (default three); no automatic removal or automatic rollback after database/configuration migration. The user must retain a restorable VM/data snapshot. Cached configuration backups, audit records and monitoring data are not deleted by cleanup.
- The browser still uses Malcolm's nginx proxy, so it can be briefly unavailable while Malcolm is stopped. The detached worker persists independently of the browser; this is not an independent out-of-band HTTPS service.
- External storage settings are root-managed in `/etc/malcolm-updater/storage.json`, not editable through the browser. The signed sensor catalog stays at its original location and must be sized separately.
- Existing sensor catalog grants/receipts/installation history conservatively protect referenced releases, even when a grant has expired. Runtime cleanup is limited to older versions not used by any container and not retained for rollback. Do not run concurrent CLI operations and browser cleanup.
- Older releases without supported assets and valid official digest metadata are rejected; support for every historical release is not claimed.

## 0.4.18 hotfix 1

- Fix bootstrap hostname validation: rename the obsolete-content cleanup loop variable so it no longer shadows the hostname validator in `setup.main()`.
- Add bootstrap regression tests for both Malcolm and Hedgehog profiles. The container image and version tag remain unchanged.

## 0.4.18 hotfix 2

- Recognize an exact earlier updater-generated nginx template when the original updater-managed read-only mounts are present in both Compose and the running container. Compare with locally retained earlier Malcolm nginx images only, using the current authentication mode. Unknown or modified configurations still block replacement.
- Regenerate the route from the current image and retain the existing legacy configuration file. Never pull images for the template comparison.
- Add `proxy_install.py --check` and run the read-only compatibility check before restarting the management backend. Existing transfer image and version tag are unchanged.
