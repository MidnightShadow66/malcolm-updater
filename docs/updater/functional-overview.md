# Malcolm Update Management: functional overview

Version described: **0.9.0** (status 11 December 2026). Malcolm Update Management is the name of the
management interface; the package, services and paths are called `malcolm-updater`.
Audience: Malcolm maintainers reviewing the updater for integration, and administrators who run it.

> Items marked **(assumption)** are not yet confirmed against the source code. Items marked **(not tested)** exist but have not been verified in the test environment.

## 1. Purpose

Malcolm Update Management is an add-on for Malcolm that updates two things from one place:

1. **Malcolm itself**, to a newer Malcolm release.
2. **Hedgehog sensors**, which capture network traffic and forward it to Malcolm.

Hedgehogs never fetch updates from the internet. Malcolm prepares a release, verifies it and signs it; each Hedgehog then pulls it from Malcolm. An administrator approves every Hedgehog update: the download and the installation separately, or both at once with *Download & install*, in which case Malcolm signs the installation itself after the SHA-256 confirmation, inside the Hedgehog's install window. Time windows, bandwidth and data limits apply per Hedgehog or per transfer profile, so sensors on 4G/5G, satellite or other constrained links can be updated without saturating them.

### Out of scope

- Periodic detection content (ClamAV, YARA and similar). This is a separate project.
- The certificates and CA used for log forwarding (Filebeat → Logstash). The updater deliberately does not touch them (see §6).

## 2. Terms

| Term | Meaning |
|---|---|
| Malcolm | The Malcolm host that runs the updater's management side and serves releases. |
| Hedgehog | A sensor running Hedgehog Linux that receives updates from Malcolm. |
| Join | Registering a Hedgehog with the updater so that it trusts Malcolm and Malcolm trusts it. |
| Join window | A time-limited period in which Hedgehogs from configured networks may ask to join. |
| Transfer profile | A named set of windows and limits for a type of link (for example *4G/5G* or *Satellite*). |
| Download window / install window | The days and times in which a Hedgehog may download or install. |
| Group | A free label (site, rollout ring, pilot) used to filter and select Hedgehogs. |

## 3. Components

See the architecture diagram for how they connect.

### On Malcolm

| Component | Runs as | Function |
|---|---|---|
| `malcolm-updater-web` (systemd) | installation user `malcolm` | Management back end: the UI and API on a Unix socket, and the bridge to the scripts that prepare and install releases. Reached through Malcolm's nginx at `https://<Malcolm>/updater/`, behind Malcolm's own authentication, via `/run/malcolm-updater-proxy/web.sock`. |
| Container `malcolm-updater-1` | `PUID:PGID`, `network_mode: host` | The **sender** (`policy_server.py`). Listens on 8448/tcp with mutual TLS. Serves signed manifests, archive chunks and installation jobs; accepts join requests, status reports and results; enforces windows and limits within Malcolm's uplink share. |
| `malcolm-updater-priv` (systemd) | root | Small privileged helper on `/run/malcolm-updater-priv/priv.sock`. Performs a fixed set of actions only: UFW rules labelled `malcolm-updater:`, the managed block in `/etc/ntpsec/ntp.conf`, the timezone, and optional traffic shaping with `tc`. |
| `malcolm-updater-host.path` + `.service` | root | The helper writes timezone and ntpsec requests to `/run/malcolm-updater-priv/host-request.json`. A `PathChanged` unit starts the service, which sets the timezone and enables or restarts ntpsec. The helper cannot do these steps itself because it runs without `CAP_SYS_ADMIN` (since 0.7.4). |
| UI | browser | Tabs **Malcolm · Hedgehogs · Activity · Storage · Settings**. Malcolm's clock and timezone are shown top right. |

### On a Hedgehog

| Component | Runs as | Function |
|---|---|---|
| `malcolm-updater-sensor.timer` + `.service` | installation user `sensor` | The **agent** (`sensor_agent.py`). Completes the join, reports version, free disk space and clock, fetches signed installation jobs, starts the installer and reports the result. Checks the NTP block every cycle and right after joining, and asks the helper over `priv.sock` to repair it when it differs. |
| Container `malcolm-updater-1` | — | The **download client** (Rust). Polls Malcolm, downloads archive chunks and verifies the SHA-256. See §4. |
| `malcolm-updater-priv` (systemd) | root | The same helper as on Malcolm. On a Hedgehog it accepts only `ntp-status`, `ntp-apply` and `tz-set`, and writes the NTP block. |
| `malcolm-updater-host.path` + `.service` | root | The same queue runner as on Malcolm; restarts ntpsec after the helper has changed the NTP block. |

## 4. The Hedgehog download client (Rust)

### What it does

- Connects to the sender on 8448/tcp with mutual TLS, using the client certificate the Hedgehog received when it joined.
- Verifies the Ed25519 signature on each manifest against Malcolm's release signing key (`SIGNING_PUBLIC_KEY_HEX`) before acting on it.
- Downloads the release archive in chunks and resumes after interruptions. It keeps its state per manifest in a persistent directory: the partial archive, the current offset, the signed envelope, the finished archive and a receipt acknowledgement.
- Uses one connection per poll (since 0.7.17): the offer, every missing chunk and the staging report go over the same TLS connection, request and reply in turn. Each chunk is still checked (SHA-256), written to disk and checkpointed before the next is asked for. If the connection drops, also in the middle of a chunk, the client connects once more and continues from the checkpoint without reporting an error; it closes the connection at the end of the poll.
- Waits when the sender says so. Outside the download window, at a data limit or when no transfer slot is free, the sender answers with a pause, its reason (`window`, `limit`, `busy`) and when to ask again (`retry_after`: until the window opens, at most an hour; 15 minutes at a limit; a minute when busy). The client logs `transfer_paused` once per reason and waits that long (1 s to 1 h); this is not an error, so the error backoff (60 s doubling to 5 minutes) does not grow.
- Chunk size comes from the signed manifest. Releases prepared since 0.7.17 use 4 MiB chunks, the largest size accepted; releases prepared with 256 KiB keep working.
- Mixed versions work both ways. Client and sender agree on the protocol in the TLS handshake (ALPN `malcolm-updater/2`). A 0.7.16 client offers nothing and gets one request per connection and the old empty reply for "not now"; a 0.7.17 client facing a 0.7.16 sender does the same. The Python agent on the Hedgehog keeps one request per connection.
- Verifies the SHA-256 of the complete archive against the value in the signed manifest, then reports to Malcolm that the archive is staged. Malcolm shows *SHA-256 confirmed* only after it has processed that report.
- Since client 0.2.1 it repeats the staging report on every poll while Malcolm still offers the approved manifest, without hashing the archive again. A Malcolm restored from a snapshot, or a Hedgehog that joined again with a new certificate, therefore converges without deleting state. The installer checks the SHA-256 again before it uses the archive.

### How it is built

- `Cargo.lock` is committed and the build uses `cargo --locked`.
- The release binary is linked statically (`+crt-static`) and rebuilds bit-identically with the same toolchain.
- `tools/build-release.sh` builds it in the official Rust image pinned by digest (`rust:1.93.0-bookworm@sha256:…`); only fetching the locked dependencies has network access. `tools/package.py` then makes the installation file and records the source commit, the image and the digests in `BUILD-PROVENANCE.json`. For upstream, the image is built by a GitHub workflow; no binary is part of a pull request.

### Why a separate compiled client

The client is the part that runs unattended on every sensor, handles data received over the network, and keeps transfer state across interruptions. Rust was chosen for two reasons:

- **Safety.** Rust is memory-safe, which matters for a long-running process on a sensor that parses data received over the network.
- **Transfer control.** It gives the low-level control the transfer needs: resumable chunked downloads with a durable checkpoint after every verified chunk.

The rest of the updater (management service, sender, agent) is Python.

**Where limits are enforced.** Only on Malcolm. The windows, data limits and rates set in the UI are enforced by the sender (`policy_server.py`, `transfer_policy.py`): outside a window it pauses the transfer, it reserves data per window, day and month (per chunk, before sending it), and it paces chunks at the lower of the window limit and a fair share of Malcolm's uplink. At very low rates it sends smaller blocks, at least one every two seconds or so, so the client's 20 s read timeout never runs out. With *yield to other traffic* it uses TCP-LP (see §5.5) and marks the packets DSCP CS1; whether a network honours DSCP is outside the updater's control.

The client has no limits of its own (since 0.7.16, client 0.3.0): it downloads what the sender serves. The earlier rate, byte-budget and UTC-window settings (`TRANSFER_BITS_PER_SECOND`, `BYTES_PER_HOUR`, `BYTES_PER_DAY`, `BYTES_PER_MONTH`, `TRANSFER_WINDOW_UTC`) were off by default and not connected to the UI. The installer removes them from an existing `config/updater-client.env`, keeping every other line, and deletes the client's `budget.json`.

## 5. Functions

### 5.1 Joining a Hedgehog

Common steps:

1. In the UI, **+ Add Hedgehog** downloads the trust profile `malcolm-profile.json` (server name, address and Updater CA).
2. The administrator copies the profile to the Hedgehog.
3. On the Hedgehog, as root: `install.run --join /tmp/malcolm-profile.json`.
4. The Hedgehog creates a key and a certificate signing request, and shows an **8-digit verification number** (for example `1234 · 5678`).

Then one of two routes:

**Route A: paste a code.** The Hedgehog also shows a registration code. The administrator pastes it into **+ Add Hedgehog → Check code**, compares the verification number and clicks **Join Hedgehog**. The Hedgehog's address is allowed in the firewall; it can be corrected when the Hedgehog is behind NAT. The Hedgehog then fetches its certificate.

**Route B: join window.** The administrator sets *Networks allowed to ask to join* and opens the window (for example 30 minutes). UFW temporarily allows those networks. The Hedgehog announces itself, the list shows *N new Hedgehogs want to join*, the administrator compares the verification number and clicks **Approve**. The window closes by itself.

Completion: the agent picks up the approval and runs `setup --accept`, which writes `config/updater-client.env`. This also works when the Hedgehog's stack is not running; the version is then read from the Compose file (since 0.7.14). An approval is valid for 24 hours. A Hedgehog that is still joining can be updated with a new `install.run` (since 0.7.15).

Recommended order (documentation, not enforced): set up the Hedgehog itself first (configure, `auth_setup`, start, check forwarding), then join it to the updater. The most powerful channel, installation, gets trust last.

### 5.2 Preparing a Hedgehog release

Under **Malcolm → Prepare Hedgehog Release**, the updater collects the images for a Hedgehog version, verifies them, and places them in the catalogue as an archive with a signed manifest.

### 5.3 Updating a Hedgehog

The UI shows each Hedgehog's progress as five phases: **Joined → Download → SHA-256 → Install → Done**.

| Phase | Sub-states | Who acts |
|---|---|---|
| Joined | *ready for download*; *waiting for the Hedgehog to finish joining*; *waiting for the Hedgehog stack*; *Approval expired* | — |
| Download | *Download approved · waiting for the Hedgehog* (or *Download & install approved*); *Downloading* (with %); *Paused · outside its download window* | Administrator approves; Hedgehog downloads |
| SHA-256 | *SHA-256 confirmed · ready to install*; with Download & install *installs in its install window* or *install held: <reason>* | Hedgehog verifies and reports; Malcolm confirms |
| Install | *Installation approved · starts in its install window*; *Installing* | Administrator approves; Hedgehog installs |
| Done | *Installed <version>* or *Failed · <reason from the installer>* | Hedgehog reports |

1. **Approve download**, per Hedgehog or in bulk, valid for a number of hours (default 168). Malcolm refuses when the Hedgehog has reported too little free space, has never reported, or has no running stack.
2. The client downloads in chunks over one connection per poll; the sender serves them only within the Hedgehog's download windows and limits, and otherwise tells the client to pause. Malcolm shows the progress from the sender's side.
3. The client verifies the SHA-256 and reports staging. Malcolm then shows *SHA-256 confirmed*.
4. **Approve installation.** Malcolm signs an installation job for exactly that Hedgehog and version, with an expiry time. The disk check uses the installer's own estimate: max(8 GiB, 3 × unpacked size, 6 × archive size) plus a 10 GiB reserve.
5. The agent starts the installer within the install window, as the installation user, and reports *installed* or *failed* with the reason.

There is no automatic installation based on a download approval alone.

**Download & install (0.9.0).** One decision for both steps, with one validity, per Hedgehog or in bulk
(Hedgehogs without the pull agent are skipped with a reason). Once a minute the management backend
looks at each such approval. It signs the installation job, with the same function and checks as step 4,
only when: the approval is still current (not revoked, not replaced by a later *Approve download*, not
expired), the sender's SHA-256 receipt exists and matches Hedgehog, release and approval, the Hedgehog
is inside its install window, and the Docker space check passes. Too little space holds the
installation with a visible reason (space needed and available) and one line in the decision log; it
continues by itself when space is freed. Once an installation of this approval has a result, nothing is
retried by itself. *Revoke* ends the approval before the installation starts. The decision log records
the decision and each automatic step (user `automatic`) with the same decision id. All state is in
files, so a restart of the backend continues where it stopped; an error for one Hedgehog does not stop
the others.

### 5.4 Updating Malcolm itself

On the **Malcolm** tab: choose a version, prepare it, run a configuration audit (PASSED/FAILED), and install it as a job. **Prepare & Install Malcolm** (0.9.0) does both after one confirmation: it installs only when preparation ends READY TO INSTALL, the gate of *Install Malcolm Release*; the installation's own audit still stops it on FAILED, and the job output and decision log say at which step it stopped. The preflight checks, among other things, free disk space and whether the transfer port (`UPDATER_LISTEN`) is reachable. It also shows the TCP-LP warning of §5.5 when it applies; that warning blocks nothing.

### 5.5 Transfer profiles, windows and limits

Built-in profiles:

| Profile | Link capacity | Icon | Note |
|---|---|---|---|
| *Always* | — | none | Default: always on, no limits |
| *4G/5G* | 150 Mbit/s | 4G/5G | |
| *Satellite* | 100 Mbit/s | Satellite | |

Administrators can add their own profiles. Editing a built-in profile stores an override; **Reset** restores the default.

A profile contains:

- download and install windows (days and times, also across midnight);
- a rate in kbit/s or as a percentage of the link;
- data limits in MB per window, per day and per month (with the month's start day);
- the link capacity;
- *yield to other traffic*, DSCP CS1, keep the previous image, delete the archive after verification;
- the link type icon (since 0.7.15): LAN, Fibre, DSL/Cable, 4G/5G, Satellite, Radio link.

A Hedgehog follows a profile or has its own windows and limits (*Custom*, no icon). The icon belongs to the profile because the profile already describes the link.

**Yield to other traffic (TCP-LP).** The sender asks the kernel for the TCP-LP congestion control on each transfer connection. It runs without privileges, so this works only when the `tcp_lp` module is loaded and `lp` is in `net.ipv4.tcp_allowed_congestion_control`. The installer arranges both on Malcolm (`/etc/modules-load.d/malcolm-updater.conf` and `/etc/sysctl.d/90-malcolm-updater.conf`, the existing list plus `lp`), applies them at once and keeps them across reboots; the default congestion control is not changed. When TCP-LP is not available and a profile in use has *yield to other traffic* on, the profile's card under **Settings → Transfer profiles** and the Malcolm tab show: *TCP-LP is not available on this Malcolm; "yield to other traffic" has no effect. Reinstall the updater or load tcp_lp.* The sender logs the refusal once (`tcp_lp_unavailable`) and continues with the default algorithm; the profile's rate limits apply either way.

Malcolm's uplink share is 50 % of the port speed by default, with at most 32 transfers at once; since 0.7.17 a transfer holds its slot for its whole connection, and above the maximum Hedgehogs wait in turn (*busy*, every 60 s). Optional traffic shaping with `tc` **(not tested)**. Downloads under restrictive data limits over a real link are **(not tested)**.

### 5.6 Groups and filters

Groups are labels only, used to filter and select; a Hedgehog can be in several groups. The Hedgehog list filters on *All, Low disk, Clock drift, Needs approval, In progress, Installed, Failed or offline*, plus group, profile and free-text search.

### 5.7 Time

- Malcolm gets NTP servers and a timezone at installation (`--ntp`, `--timezone`) or under **Settings**.
- Hedgehogs use Malcolm as their first time source, then the same servers. This is enabled by *Malcolm serves time to Hedgehogs*.
- The managed block in `ntp.conf` sets `tos minsane N` (N = number of servers, at most 3) and is written again if something removes it.
- All windows and times are in Malcolm's timezone.
- A clock difference of more than 60 s marks the Hedgehog with *Clock drift*.

### 5.8 Firewall

- **8448/tcp** (Hedgehog → Malcolm, mTLS) is closed by default. The helper opens it per joined Hedgehog, for that Hedgehog's address only (label `malcolm-updater:sensor:<name>`), and closes it again when the Hedgehog is removed.
- An open join window temporarily allows the configured networks (label `malcolm-updater:window:<net>`, for example `192.0.2.0/24`).
- An existing manual rule for a joined Hedgehog is taken over and relabelled without interruption.
- **123/udp** (NTP, Hedgehog → Malcolm) needs no rule from the updater: Malcolm's firewall already allows it. Rules labelled `malcolm-updater:ntp:<name>` from earlier versions are removed.
- Other UFW rules are never changed.

### 5.9 Storage

The **Storage** tab shows release files, images and what can be removed. Retention after an installation **(not tested)**.

### 5.10 Audit

Administrator decisions are kept in a decision log (**Activity → Decisions**). Registration codes are never written there. Steps the updater takes by itself on an earlier decision (Download & install) are logged with user `automatic` and that decision's id.

### 5.11 Interface

Tabs in this order: Malcolm, Hedgehogs, Storage, Settings, Activity. The theme (Light, Dark Blue, Dark Green) is chosen in the menu under the user name, operable with the keyboard, and stored per browser.

## 6. Trust model

| Anchor | Where | Protects |
|---|---|---|
| **Malcolm Updater CA** (EC, `CN=Malcolm Updater CA`, 10 years, pathlen 0) | Malcolm, `/var/lib/malcolm-updater/host/private/` | Issues the sender's server certificate and one client certificate per Hedgehog (mTLS on 8448). |
| **Release signing key** (Ed25519, `release.key`) | Malcolm | Signs manifests and installation jobs. Hedgehogs verify with `SIGNING_PUBLIC_KEY_HEX`. |
| **Trust profile** (`malcolm-profile.json`) | Downloaded from the UI, copied to the Hedgehog | The starting point of trust when joining. |
| SHA-256 of the image archive | In the signed manifest | Integrity of the download. |

The updater's channel keeps its own pinned trust, separate from Malcolm's log-forwarding certificates (`logstash/certs/ca.crt`, created by `auth_setup`). A fault in one channel therefore does not widen the impact in the other.

## 7. Privilege model

- Only the helper and the queue runner for timezone and ntpsec run as root, on Malcolm and on each Hedgehog. Everything else runs as the installation user, like Malcolm's own containers.
- The web service and the Hedgehog agent reach the helper only through `priv.sock`; only the helper writes the queue file.
- The helper accepts a fixed list of operations with strict validation, and changes only labelled UFW rules, the managed `ntp.conf` block, the timezone and `tc`.
- State lives in `/var/lib/malcolm-updater/`: `host/` (catalogue, approvals, policies, profiles, `groups.json`, receipts, and the CA in `private/`), `client/` (TLS, state, and `private/enrollment.json` while joining) and `web/`.

## 8. Installation and removal

- **One installation file** per release: `malcolm-updater-<version>-install.run`, with a `.sha256` next to it. It unpacks itself and first verifies its own contents. The role (Malcolm or Hedgehog) is read from `config/process.env` (`MALCOLM_PROFILE`). The same command installs and upgrades. No backup is made.
- A new Hedgehog uses `--join PROFILE` once.
- On Malcolm the installer also makes TCP-LP available to the sender (§5.5).
- **Removal:** `uninstall.sh --yes` removes the units, containers, the nginx route, the labelled UFW rules, the shaping and the NTP block (the original `ntp.conf` is restored), the TCP-LP files (with `lp` taken out of the allowed list and the module unloaded when no connection uses it), and the files and state.

## 9. Design decisions

1. **Pull, not push.** The Hedgehog fetches and Malcolm offers. Malcolm never needs to reach a sensor, which suits NAT, 4G/5G and satellite links.
2. **Two approvals, with a check in between.** Downloading is cheap to undo; installing is not. *SHA-256 confirmed* separates the two.
3. **Signed manifests and jobs in addition to mTLS.** A Hedgehog executes only what Malcolm's release key signed, for exactly that Hedgehog and version, with an expiry time.
4. **Firewall closed unless needed.** Per address, labelled, and closed again automatically. The join window is temporary and limited to configured networks.
5. **Minimal root.** One confined helper with a fixed set of actions.
6. **One installation file** for install and upgrade, with role detection.
7. **Own trust anchor**, separate from Malcolm's forwarding CA and `auth_setup`.
8. **Malcolm's timezone** as the only time for windows and display.
9. **Warnings do not block** except where needed: disk space at approval, and a stack that is not running.

## 10. Status and open points

Not tested yet:

- downloads under restrictive data limits over a real link (windows and pauses are covered by the transfer tests and test environment);
- traffic shaping;
- retention after an installation;
- the Malcolm update 26.08 → 26.09 again.

Not built:

- a check of the log-forwarding CA during join (deliberately postponed);
- an install file with Malcolm's identity built in.

Known limitations:

- **No pipelining.** The client asks for one chunk at a time and waits for it; on a link with a long round trip the line idles for one round trip per chunk (4 MiB).
- **High-latency links** (geostationary satellite, about 600 ms round trip) are not tuned or tested yet.
- **Transfer slots per connection.** `max_transfers` (default 32) counts connections, held from the first chunk until the Hedgehog closes. Above it Hedgehogs wait in turn (*busy*, asking again every 60 s), and a slow Hedgehog holds its slot longer.
- **Data limits per chunk.** Limits are reserved per chunk before it is sent; with 4 MiB chunks up to one chunk of a limit can stay unused.
- **Changes during a pause.** A pausing Hedgehog asks again when `retry_after` has passed. A window or profile changed in the meantime takes effect then: at the latest after an hour, or 15 minutes at a data limit.

Open for integration (to be agreed with the maintainers):

- **Host services.** Malcolm has no permanent host services today. Upgrading Malcolm cannot run from a container of the stack being stopped, so a host service is unavoidable. The proposal keeps it to the web service (as `malcolm`) and the root helper, both hardened.
- **Port 8448/tcp.** Published for mTLS from Hedgehogs, following the precedent of the Hedgehog reachback ports 8005/8006, protected by UFW.
- **Compose integration** in `docker-compose.yml` and `docker-compose-dev.yml`, and a GitHub workflow for the image.
