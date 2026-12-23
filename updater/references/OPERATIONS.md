# Malcolm Update Management (updater 0.9.0) — Operations guide

This guide replaces the Dutch 0.4.12 reference. The current package is
intended for existing Malcolm and Hedgehog Linux amd64 installations. It is not
a Malcolm OS installer. The Malcolm host downloads and processes releases, and
hosts the management interface. Missing required assets, checksums, migration
conflicts and mixed image tags block installation. Sensor version information in
the interface is the last confirmed installation, or unknown; the installer
checks the actual running version over SSH.

## 0.9 at a glance

The management interface is now called **Malcolm Update Management**; the package, commands, services
and paths keep the name `malcolm-updater`. Tabs: Malcolm, Hedgehogs, Storage, Settings, Activity. The
theme (Light, Dark Blue, Dark Green) is chosen in the menu under the user name at the top right; it is
stored per browser.

**Download & install (Hedgehogs).** Next to *Approve download* a Hedgehog offers **Download & install**:
one decision for both steps, with one validity. After the download is confirmed by SHA-256 (the
sender's receipt), Malcolm signs the installation job by itself once the Hedgehog is inside its install
window and has enough free Docker space; the Hedgehog then installs as with *Approve installation*.
Points to know:

- Nothing is signed before the SHA-256 confirmation, and nothing outside the install window.
- Too little Docker space holds the installation: the list shows the reason with the space needed and
  available, the decision log has one line, and it continues by itself when space is freed, within
  the validity of the approval.
- Once an installation of this approval has a result (installed or failed), nothing is retried by
  itself; *Retry installation* is the administrator's decision.
- *Revoke* ends it at any time before the installation starts; a later *Approve download* replaces it.
- In a selection, Hedgehogs without the pull agent are skipped, each with its
  reason; the others are approved. The separate *Approve download* and *Approve installation* still work.
- Activity shows the decision and each automatic step (user `automatic`) with the same decision id.

**Prepare & Install Malcolm (job 13).** One confirmation prepares Malcolm's release and runs the
configuration audit; only when the release is READY TO INSTALL does the installation start at once,
the same installation as *Install Malcolm Release*. If preparation does not end READY TO INSTALL,
nothing is installed. If the installation's own audit ends FAILED, the installation stops as before;
the job output and the decision log say at which step the combined action stopped. The separate
buttons stay.

## 0.7 at a glance

All commands in this guide run as root after `su -`; the updater does not use sudo.

**Who runs what.** Only `malcolm-updater-priv` (the privileged helper) runs as root. It changes
UFW rules for TCP 8448 (only rules labelled `malcolm-updater:`), the managed block in
`/etc/ntpsec/ntp.conf`, the time zone and optional traffic shaping. The management backend
`malcolm-updater-web` (Malcolm) and the agent `malcolm-updater-sensor` (Hedgehog) run as the
installation user, like Malcolm's own containers; the transfer container runs as PUID:PGID.
Upgrading from 0.6.x hands `/var/lib/malcolm-updater` to that user; certificates and state stay.

**Firewall.** TCP 8448 is closed by default. A Hedgehog that joins is allowed from exactly its
address; removing it closes it again; an open join window allows the configured networks until it
closes. The sender runs in the host network, so UFW filters it directly and Malcolm sees each
Hedgehog's real address. A manual rule for a joined Hedgehog's address is adopted (relabelled) without
a gap. Status and rules: Settings → Firewall on TCP 8448.

**Joining.** `install.sh --join PROFILE` on the Hedgehog (the earlier name `--enroll-profile` still
works) prints a registration code with the Hedgehog's address and an 8-digit verification number and
stores it in `/var/lib/malcolm-updater/client/registration.txt`; `malcolm-updater-sensor code` shows
it again. Paste the code under Hedgehogs → + Add Hedgehog, check the number, and correct the address if
the Hedgehog reaches Malcolm through NAT. Alternatively open the join window: Hedgehogs in the allowed
networks then appear in the collapsed row above the list ("N new Hedgehogs want to join"), with
Approve and Reject. The CLI, services and OS user keep the name `sensor`.

A Hedgehog can join before its stack has ever run (recommended order is still: configure,
`auth_setup`, start, then join). Joining records the release in its Compose file; the list shows
*Joined · waiting for the Hedgehog stack* and download and installation stay blocked until the
Hedgehog reports a running version, within one agent cycle after `./scripts/start`. Until a Hedgehog
has reported at all it shows *Joined · waiting for the Hedgehog to finish joining*, without a download
button. A Hedgehog that is still joining can be updated with the same installer (no `--join`); its new
agent finishes joining in the next cycle.

**Time.** All times and windows use Malcolm's time zone (`timedatectl`); the header shows Malcolm's
clock with its zone abbreviation (for example `19:43 CET`). Set NTP servers at installation (`--ntp`,
optionally `--ntp-replace`) or under Settings; Hedgehogs receive Malcolm first, then the same servers.
A Hedgehog whose clock is more than 60 s off is listed under *Clock drift*. The updater's block in `/etc/ntpsec/ntp.conf` also sets `tos minsane` to the number of
its servers (at most 3), and is written again when something removes or changes it.

**Groups.** Groups label Hedgehogs (site, rollout ring, pilot) for filtering and selecting; a Hedgehog
can be in several. Create, rename and delete them with *Groups* above the list; assign them in the
details panel or for a selection in the bulk bar. Deleting a group leaves the Hedgehogs, approvals and
windows unchanged. All changes are in the decisions log (Activity) and stored in
`/var/lib/malcolm-updater/host/groups.json`.

**Link type.** A transfer profile carries a link type (LAN, Fibre, DSL/Cable, 4G/5G, Satellite, Radio
link, or none), chosen in its editor under Settings → Transfer profiles. The profile and every Hedgehog
following it show the matching icon; the list filters by profile. A Hedgehog with its own windows and
limits (*Custom*) has no icon. Built-in: *4G/5G* and *Satellite* carry their own type, *Always* none.

**Disk space.** Approving an installation uses the installer's own estimate for the release
(max(8 GiB, 3× unpacked, 6× archive) + 10 GiB reserve) against the free space the Hedgehog reported;
the list shows *Low disk* with both figures. A failed installation shows the installer's reason.

**Remove the updater.** `bash /opt/malcolm-updater/uninstall.sh --yes` (as root) removes the updater
from a Malcolm or Hedgehog: units, containers and images, the nginx route, labelled UFW rules, its
traffic shaping, its ntpsec block (the original `ntp.conf` is restored), on Malcolm its TCP-LP files
(and `lp` from the allowed congestion controls), and its files and state. Malcolm or Hedgehog, the time
zone and the ntpsec service state stay.

**Windows and limits.** Each sensor follows a profile (default *Always*: no limits) or its own set
of download and install windows with kbit/s or % of the link, MB per window, per day and per month
(with the month's start day). Built-in profiles: *Always*, *4G/5G* (150 Mbit/s link) and *Satellite*
(100 Mbit/s link); editing one stores an override, Reset restores the default. Malcolm's uplink share protects its own management interface.
Only Malcolm's sender enforces windows and limits; the Hedgehog's download client has none of its own
(since 0.7.16; the installer removes its former settings from `config/updater-client.env`).

**Transfers (0.7.17).** New Hedgehog releases are prepared with 4 MiB chunks (256 KiB before; releases
prepared earlier keep their size and keep working). A 0.7.17 Hedgehog uses one connection per poll for
the offer, every chunk and the staging report; request and reply take turns (no pipelining). Outside
its download window, at a data limit or when no transfer slot is free, the sender answers with a pause
and when to ask again; the Hedgehog logs `transfer_paused` once and waits without counting an error,
and the list still shows *Paused · outside its download window*. Points to know:

- The transfer slot (`max_transfers`, default 32) is held per connection, from the first chunk until
  the Hedgehog closes. Above `max_transfers` Hedgehogs wait in turn: each is told *busy* and asks again
  every 60 s. A slow Hedgehog holds its slot longer.
- Data limits are reserved per chunk before it is sent, so per 4 MiB for new releases: close to a
  limit, up to one chunk of it can stay unused.
- A pausing Hedgehog asks again when the pause ends. A window or profile changed meanwhile takes
  effect then: at the latest after an hour (15 minutes at a data limit).
- Mixed versions work both ways: Hedgehogs on 0.7.16 keep one connection per chunk against a 0.7.17
  Malcolm, and a 0.7.17 Hedgehog does the same against a 0.7.16 Malcolm. The protocol is agreed in the
  TLS handshake (ALPN `malcolm-updater/2`). Upgrade Malcolm first all the same.

**Yield to other traffic (TCP-LP).** On Malcolm the installer loads `tcp_lp` and adds `lp` to
`net.ipv4.tcp_allowed_congestion_control` (files `/etc/modules-load.d/malcolm-updater.conf` and
`/etc/sysctl.d/90-malcolm-updater.conf`; the existing algorithms and the default stay), so the
unprivileged sender can use TCP-LP. Check with `cat /proc/sys/net/ipv4/tcp_allowed_congestion_control`.
If TCP-LP is unavailable while a profile in use asks for it, its card and the Malcolm tab show a
warning; nothing is blocked and the rate limits still apply.

### Install or upgrade: one file for Malcolm and Hedgehog (as root)

`malcolm-updater-0.9.0-install.run` contains the whole package and checks it before changing anything.
The same command installs and upgrades; the file finds out from `config/process.env` whether the host
is Malcolm (`/home/malcolm/Malcolm`) or a Hedgehog (`/home/sensor/Malcolm`). No backup is made; the
state in `/var/lib/malcolm-updater` is kept.

Malcolm, first installation or upgrade:

```bash
bash malcolm-updater-0.9.0-install.run --ntp 192.0.2.1 --timezone Europe/Amsterdam
```

Leave out `--ntp`/`--timezone` to keep the current time settings. A Hedgehog that has joined is upgraded
with the same file and no options:

```bash
bash malcolm-updater-0.9.0-install.run
```

A new Hedgehog joins once with the trust profile from **+ Add Hedgehog** (`--enroll-profile` is the
earlier name of `--join`):

```bash
bash malcolm-updater-0.9.0-install.run --join /tmp/malcolm-profile.json
```

`--verify-only` checks the file without installing; `--root DIR` names the Malcolm directory when it is
not in one of the two default places.

Upgrade Malcolm first. A joined 0.6.x Hedgehog keeps working with a 0.9.0 Malcolm.

## Install the complete updater release

The release is `malcolm-updater-0.9.0-install.run` with its external `.sha256`; there is no separate
archive. It installs or upgrades from any earlier 0.5.x through 0.7.x package. Installing the updater
does not itself install another Malcolm application release.

### Clean VM or restored snapshot

Use fresh Malcolm and Hedgehog VMs (or restore their clean, pre-updater snapshots).
Complete upstream Malcolm installation, configuration and authentication first.
Verify that the intended `MALCOLM_PROFILE` is present in `config/process.env` and
that the stack is running. The default installation roots are
`/home/malcolm/Malcolm` and `/home/sensor/Malcolm`. Use a unique DNS-compatible
hostname for each VM. Establish trusted host keys and SSH access in advance.
If the restored snapshot already contains an updater installation, follow the
existing-installation precautions below; do not delete its state or re-enroll
an existing sensor merely because the VM was restored.

### Existing updater installation

Ensure no management job, CLI update or sensor transfer is active. Updating the
updater recreates its own container and restarts the Malcolm management backend;
this requires a maintenance window even though normal Malcolm application
updates keep the transfer service running. Record the current updater version
and retain a restorable VM/data snapshot. Preserve `/var/lib/malcolm-updater`,
the native configuration directories and the release cache. The installer makes
no backup.

The same full-package procedure applies to installed 0.5.0 through 0.5.3 packages.
Existing updater credentials, enrollment, transfer policy and release/audit state
are retained by the installers. A restored VM must still have coherent VM/data
state and valid certificates; a package update cannot repair mismatched snapshots.

After the checksum gate, the package installer clears generated Python bytecode
under its own `scripts` directory. Release archives have normalized timestamps;
clearing that cache prevents same-sized sources from retaining an older module.
It does not remove release caches, audit reports or persistent configuration.

### Verify and install

Copy the file and its checksum into `/tmp` through a trusted channel, check them, and install as root
(the package expects Debian host Python 3.11 or later and Docker Compose v2). The file checks its own
payload again before it changes anything; `BUILD-PROVENANCE.json` in `/opt/malcolm-updater` records the
source commit, the pinned Rust image and the digests it was built from.

Malcolm:

```bash
cd /tmp
sha256sum -c malcolm-updater-0.9.0-install.run.sha256
bash malcolm-updater-0.9.0-install.run
```

Hedgehog that has joined (a new Hedgehog uses `--join`, see above):

```bash
cd /tmp
sha256sum -c malcolm-updater-0.9.0-install.run.sha256
bash malcolm-updater-0.9.0-install.run
```

The payload records explicit modes for its public code files and directories.
The installation file extracts it with `-p`, which restores those modes even with
`umask 077`, keeping the installed scripts readable by the unprivileged worker.
`--no-same-owner` leaves ownership with the installing account. Its temporary
staging directory remains private. Do not recursively relax
permissions on private updater state, credentials or Malcolm configuration.

Install the required host utilities from trusted package repositories or approved
offline media if absent: Python 3, python3-dotenv, python3-ruamel.yaml, OpenSSL,
Docker Compose v2, rsync, git, xz-utils (XZ 5.4 or newer), coreutils, util-linux, ufw, ntpsec and tmux. The web installer
attempts to install tmux via apt if absent. Do not run it on Hedgehog.

On Malcolm the installation file runs `install-web.sh` itself. To run it again, for example to reset the
password, as root:

```bash
cd /opt/malcolm-updater
./install-web.sh
```

On a clean installation set the separate
`updater-admin` password (minimum 12 characters). Existing accounts are retained;
`./install-web.sh --reset-password` explicitly resets the password. Malcolm nginx
is recreated briefly to install the route. Use the existing trusted Malcolm HTTPS
certificate and browse to `https://MALCOLM_IP/updater/`. Sign in to Malcolm and then
sign in as `updater-admin`. The backend is independent of the Malcolm containers
and uses `/run/malcolm-updater-proxy/web.sock` (mode 0660, nginx worker GID). The
external port 8449 is retired; existing direct HTTPS certificates and settings
are retained unused for rollback. There is no need for a new management firewall
rule. During a Malcolm restart the public URL is temporarily unavailable; the
browser reconnects and the job continues independently. After installing 0.9.0,
reload the browser page, sign in and use Refresh Releases. Catalog loading now
uses the absolute installed script under an isolated Python interpreter as
`malcolm`; it does not depend on the shell's working directory or `PYTHONPATH`.

Confirm `VERSION` is `0.9.0` and the updater container uses
`malcolm-updater:0.9.0-local`. A failure from either installer must be investigated
before proceeding with a Malcolm release update. Keep the current audit evidence;
do not clear it to bypass an installation gate.

### Remove an obsolete TCP 8449 firewall rule

This applies only if an earlier 0.4.17/0.4.18 installation or restored snapshot
still has a direct-management firewall rule. Complete the full installation
above and confirm `/updater/` works before deleting the rule. The installer does
not modify UFW automatically. If there is no 8449 rule, no deletion is needed.
Run as root:

```bash
ss -H -lntp 'sport = :8449'
ss -lxnp | grep '/run/malcolm-updater-proxy/web.sock'
systemctl is-active malcolm-updater-proxy.service
/usr/sbin/ufw status numbered
```

The first command must produce no listener output. Delete only the obsolete
8449 rule, using its current rule number or matching its exact original rule.
Example for a host, only if the existing rule matches:

```bash
/usr/sbin/ufw delete allow from 198.51.100.0/24 to 192.0.2.5 port 8449 proto tcp
/usr/sbin/ufw status numbered
```

If the original rule used another source/destination, inspect the numbered list
and use `/usr/sbin/ufw delete N` with the correct number instead. Re-list rules
before removing any additional 8449-only entry, because numbers change. Do not
remove rules for TCP 443 or TCP 8448, disable UFW, or reset the firewall. Docker
published ports can use forwarding/NAT rules; test reachability from the relevant
management and sensor networks separately. The installer verifies the Unix socket
and nginx configuration; if curl is available in nginx-proxy it also probes the
socket as a process in the worker group. These checks do not replace browser
validation with the actual deployment's certificate and authentication settings.

On subsequent upgrades the updater preserves managed mounts and renders a new
`.updater-nginx.conf` from the target nginx image before stopping Malcolm. The
previous settings and config backup remain available. If nginx layout or
configuration changes cannot be safely reconciled, the upgrade is blocked before
shutdown. After a host reboot during installation, inspect checkpoints and
runtime before continuing. If the route is unavailable after Malcolm has started,
use the host console and inspect the backend and nginx logs; when no job is active,
run `./install-web.sh` to reinstall/validate the route. The transfer container
must remain in its own Compose project.

## Hedgehog pull enrollment (0.6.0)

Upgrade Malcolm first and run both installers as usual. On the Malcolm host
generate the reusable, public trust profile, passing the Malcolm IPv4 address
reachable from the sensors:

```bash
python3 /opt/malcolm-updater/scripts/onboard.py profile 192.0.2.5 > malcolm.json
```

Provision that file via a trusted channel with the Hedgehog installation
files. The profile includes the server identity and public CA, no private keys.
On a fresh, running amd64 Hedgehog, use the self-extracting installer:

```bash
bash /tmp/malcolm-updater-0.9.0-install.run --join /tmp/malcolm.json
```

Paste the printed code in **Hedgehogs → + Add Hedgehog** on Malcolm (the trust profile can also be
downloaded there). The systemd
timer on the sensor fetches and applies its own certificate over TCP 8448.
For an offline source, include the official baseline install ZIP and its
release JSON for the version running on the sensor. Prepare the sensor release,
approve download, then approve installation after SHA-256 confirmation.
The sensor reports the result in **Systems**. Its local log is accessible
through `journalctl -u malcolm-updater-sensor.service`. Release archive staging
may need enough space for a second copy if filesystem reflinks are unavailable.
A failed attempt retains the installation workspace and reports on the sensor.

The workflow uses one outbound connection endpoint from Hedgehog to Malcolm.
Legacy enrollment and SSH installation are still available for existing sensors.
Batch provisioning, automatic certificate renewal and fleet-scale qualification
are outside this release.

### Legacy certificate enrollment

On the fresh Hedgehog, the initial `install.sh` generates a CSR and prints its
path. Transfer this public CSR via a trusted management channel to Malcolm. On
Malcolm, issue the certificate with (replace the hostname, path and address):

```bash
cd /opt/malcolm-updater
./install.sh --issue /tmp/sensor01.csr --sensor sensor01 --address MALCOLM_IP
```

The command writes `/var/lib/malcolm-updater/host/sensors/sensor01.json`. Transfer
this enrollment response via the trusted channel to the matching Hedgehog. On
that Hedgehog, run:

```bash
cd /opt/malcolm-updater
./install.sh --accept /tmp/sensor01.json
```

The private key remains on its original VM. The sensor name must equal its
hostname and the CSR must belong to that sensor. The initial installed version
is detected from running Malcolm images unless `--installed-version` is supplied.
Existing enrollments remain usable when upgrading rather than starting clean.

On each VM, verify the expected name and version:

```bash
docker ps -a --filter name=malcolm-updater --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}'
cat /opt/malcolm-updater/VERSION
```

The primary container is `malcolm-updater-1` on either profile. Detection-content
distribution was removed in 0.4.17. Malcolm and Hedgehog must run on separate VMs, as the primary container
name is deliberately fixed. The Compose project names remain `updater-malcolm`
and `updater-hedgehog` for migration compatibility. Do not manually remove a
container or delete state as part of a routine update. If a name is occupied by
an unrelated container, Compose must fail rather than removing that container.
The containers have no Docker socket; host operations use the existing accounts.

## Configuration migration and verification

Host preparation checks the verified application ZIPs, merged Compose and migration plan before downloading images. A blocked preflight displays its reason in release status and the job log. After resolving the reported issue, run Prepare again. A verified cached GHCR archive is eligible for reuse. Existing valid schema-2
checkpoints remain usable; an updater package update does not rewrite an old
configuration audit into a new one.

Prepare Release now creates an immutable configuration backup and a concrete,
redacted plan before the installation can be approved. The plan binds the
backup bytes, source migration inputs, target scripts, target templates and
rules, reviewed Compose configuration, and data relocation identities. The
checksum and plan ID detect accidental evidence changes; they are not a digital
signature or protection against a malicious administrator. Install consumes that
plan. A changed configuration or release invalidates it and requires preparation
again. Installation does not silently replace the reviewed plan.

The migration planner identifies migration capabilities from release files.
Changed migration functions or helpers trigger an automatic Bubblewrap test.
The test uses a bounded temporary filesystem, separate network namespace,
a private configuration copy and read-only system Python files. Use the
Debian bubblewrap package with unprivileged user and network namespaces on
each Malcolm host or Hedgehog that runs the preflight. Install bubblewrap,
python3-dotenv and python3-ruamel.yaml from the approved offline package source
on an air-gapped system. The change remains subject to installation approval.

The isolated result must match the supported configuration rule model for
every pass. A missing migration entry point, unsupported action schema,
unavailable namespace or unexplained configuration change blocks the upgrade.
This validation covers configuration migration. Container startup, service
health and database compatibility are checked separately in the normal flow.

The planner mirrors native rule ordering, validates every required file and
value, and compares each bounded migration pass with the actual reviewed native
functions executed on temporary copies. No release module is imported into the
updater. The child has a sanitized environment, no Docker or network access,
a private temporary filesystem, resource limits and a timeout. This is a
compatibility check around hash-reviewed functions, not a general hostile-code
sandbox. The source release must already be stable so that its stop command
cannot unexpectedly migrate the backup configuration.

Only Malcolm's native scripts perform the live configuration migration. Every
pass is audited; cycles and nonconvergent plans fail before shutdown. The updater
never restores an insecure legacy default after an official transformation.
Empty, absent, custom and newly supplied values have distinct meanings. Unknown
existing keys are retained and audited, but their runtime support is not assumed.
Interpolation, duplicate keys, multiline values and ambiguous transformations
require local review. There is no ignore-differences acceptance switch.

Data relocations are independently planned. A same-filesystem move must retain
the original inode/device identity. Conflicting populated destinations,
symlinks, overlapping/chained paths and cross-filesystem moves are blocked
before application changes. This identity check establishes path continuity;
it does not hash every byte of a running database or replace a VM/data backup.

Management actions:

| Action | Result |
|---|---|
| Prepare Release | Download/validate assets and prepare a version-bound plan |
| View Plan | Show names, classifications and planned relocations, never values |
| Install | Consume the prepared plan; refuse stale configuration |
| Verify Configuration | Read-only ENV and reviewed Compose audit |
| Verify Runtime | Read-only service/image/health/application and actual container-environment checks; no installation acceptance |
| Verify Installation | Require valid configuration before and after runtime verification |
| View Audit / Download Audit | Export allowlisted redacted reports; exclude backups, raw ENV and private plans |

Preparation requires a Malcolm target newer than the running version. If Malcolm
26.10.0 is already running, selecting 26.10.0 and clicking Prepare Malcolm Release
will correctly stop before changing release state. Use Verify Runtime to inspect
that running release. Verify Configuration or combined verification additionally
requires a matching schema-2 checkpoint. It is not necessary to run Prepare merely
to repair catalog loading after installing updater 0.9.0.

### Historical example: re-audit the reported 26.10.0 upgrade from 0.5.0

Old schema-1 plans are not trusted by the new verifier. Do not edit their JSON
or reports, restore a default PIN, or rerun the entire Malcolm upgrade merely to
clear the earlier audit error. Keep the original backup and both application ZIPs
with their checksum manifest in the release directory. This is a separate recovery
procedure for the earlier reported 26.08.0-to-26.10.0 upgrade, not a fresh-install
step. After installing updater 0.9.0, confirm the original backup exists and run
as the Malcolm account:

```bash
runuser -u malcolm -- /usr/bin/python3 /opt/malcolm-updater/scripts/configuration_recovery.py \
  --root /home/malcolm/Malcolm \
  --packages-dir /home/malcolm/.local/share/malcolm-updater/releases/26.10.0/malcolm \
  --backup /home/malcolm/.local/share/malcolm-updater/releases/26.10.0/malcolm/pre-upgrade-config-26.08.0-20261203-065003-618606.tar.gz \
  --source-release 26.08.0 \
  --release 26.10.0
```

The timestamped backup path is historical evidence from that reported test run.
For another installation, replace it with that installation's original pre-upgrade
backup and corresponding source/target versions. Do not select a post-upgrade
backup as the expected original configuration. The command reconstructs ENV expectations from that
backup and official rules, reconstructs the reviewed Compose result from the
original Compose and both verified releases, and audits the current installation.
It does not change configuration, issue `status`, restart containers or overwrite
previous reports. A changed custom value remains an error. For the official
WISE legacy-PIN migration the expected host value is empty; a nonempty host value
is not automatically excused as container-side generation.

Then use the separate verification actions or run:

```bash
runuser -u malcolm -- /usr/bin/python3 /opt/malcolm-updater/scripts/runtime_validation.py \
  --root /home/malcolm/Malcolm --release 26.10.0 --mode configuration
runuser -u malcolm -- /usr/bin/python3 /opt/malcolm-updater/scripts/runtime_validation.py \
  --root /home/malcolm/Malcolm --release 26.10.0 --mode runtime
```

For combined read-only verification against the recovery plan, use `--mode all`.
This performs configuration checks before and after the runtime checks. It does
not restart containers or reinstall the current Malcolm release.

A historical recovery plan covers configuration only. Original data relocation
and updater lifecycle evidence missing from 0.5.0 cannot be recreated later.
Combined verification may report `CONFIGURATION AND RUNTIME VERIFIED`, with
`HISTORICAL MIGRATION NOT ASSESSED`; it does not rewrite history as an accepted
upgrade under the newer mechanism. The original 0.5.0 evidence remains available.

### Dashboards after a Malcolm upgrade

Malcolm, not the updater, imports its dashboards when OpenSearch Dashboards starts
(`dashboards/scripts/shared-object-creation.sh` in the `dashboards-helper` container). A dashboard is
imported again, with `overwrite=true`, when the file in the new release is newer than the stored
copy. Each dashboard file also contains the **Navigation** visualization that all Malcolm dashboards
share, and its text comes from `navigation.md` in the image. So after an upgrade that brings a new or
changed dashboard, Navigation is back to Malcolm's own links, and links added to it are gone.

Dashboards and visualizations of your own stay, and so does a Malcolm dashboard you changed yourself,
unless the release ships a newer version of that same dashboard. Keep your own links in a Markdown
visualization of your own, on a dashboard of your own (*Save as new dashboard* on a Malcolm dashboard),
and do not edit Navigation.

## Online and offline releases

Online: select GitHub, click Refresh Releases, then choose a target and prepare it.
Offline (step by step in section 9.2 of `INSTALL.md`):
use `/home/malcolm/offline/<target-version>/` for each release. Include
the official target application ZIP, the applicable profile image archives or
all their parts, the `docker_install.zip` for each target's running version and
the corresponding GitHub Releases API responses named `release-<version>.json`.
Obtain offline metadata and files through a trusted channel. The signed local
catalogue manifest does not prove upstream provenance of offline metadata.
An online workstation can prepare the directory using:

```bash
python3 scripts/offline-download.py ./<target-version> --release <target-version> --baseline <current-version>
```

Replace the angle-bracket placeholders before running. Copy the subdirectory
with `scp -r` to `malcolm@MALCOLM_IP:/home/malcolm/offline/`. In the browser select
the parent directory, then the release. The default download cache is
`~malcolm/.local/share/malcolm-updater/releases/<version>/{malcolm,hedgehog}`.
The sensor catalogue resides in `/var/lib/malcolm-updater/host/catalog/releases/`.
Allow extra capacity for images, audit files and work directories on each VM.
See GHCR.md and STORAGE.md for fallback acquisition, provenance and capacity.

The GitHub catalogue and per-version metadata share a per-user cache at
`~/.cache/malcolm-updater/github/metadata.json`. The catalogue is valid for one
hour. A stale complete catalogue remains visible with a warning during API
failure or rate limiting. Without a cache, the next permitted request time is
shown. Do not delete the cache to evade a rate limit. Stale metadata is not used
to resolve a new installation. Cache repair rejects unsafe ownership, symlinks
and hardlinks. Offline import is independent of the GitHub cache.

Host preparation verifies source and target ZIPs, performs a semantic Compose
merge in staging and invokes `docker compose config --no-env-resolution --quiet`.
Real conflicts block readiness. Installation revalidates the reviewed merge and
the bound configuration inputs; it does not silently generate a replacement plan.
Native migration must produce the planned result while preserving supported
custom values. Audits block unexplained differences without restoring values over
an official transformation.

## Transfer policy and continuity

Install the same updater package on both VMs, including existing enrolled pairs.
The sender uses its own Compose project and TCP 8448 mTLS. The installer generates
`/var/lib/malcolm-updater/{host,client}/runtime-compose.json`. On Malcolm it mounts
host Python, OpenSSL and required libraries read-only. Rerun setup after a host OS
upgrade replacing those dependencies. A manual recreation requires both the
profile file and generated override. Containers run as the installation user (PUID:PGID)
without Docker socket access. Detection-content services/timers are disabled and their code removed;
previously stored content and upstream feed settings are not intentionally erased.

Configure windows and limits per profile or per sensor (see "Windows and limits" above), in
Malcolm's time zone. Multiple windows and overnight windows are allowed. The sender
counts offered payload including retransmissions, reserves each chunk before sending
(4 MiB for releases prepared with 0.7.17) and stores counters in the receipts volume. TLS overhead and SSH traffic are excluded.
Manifest locks prevent deletion during in-flight requests; approvals and receipts
also protect catalogued releases. The systems table reports active chunk transfers
when observed. Before a live upgrade test, run `docker compose ls` and record the
updater ID, start time, and restart count. During the Malcolm stop/start sequence,
confirm that a sensor's download continues and the updater HTTPS endpoint responds.

## Clean acceptance test

1. Snapshot both configured upstream VMs before installing the updater.
2. Install on Malcolm and Hedgehog; verify exact container names, image tag,
   HTTPS access, enrollment and mTLS connectivity (TCP 8448 by default).
3. Prepare a release without installing. Verify readiness, archive integrity,
   metadata caching, restart persistence and available disk capacity.
4. Approve a sensor download; verify resume, SHA-256 receipt, separate installation
   authorization and actual runtime after installing. Exercise offline and online
   preparation as applicable.
5. Start a throttled Hedgehog download, verify the active transfer indicator, and
   attempt catalogue cleanup: it must be blocked.
6. Take a restorable VM/data snapshot, then install a newer Malcolm release.
   Verify modal behavior, reconnect, configuration preservation, container and
   pipeline health, fresh OpenSearch indexing and Hedgehog ingestion.
7. On a disposable copy, test interruption, startup failure and checkpoint-gated
   recovery. Keep audit reports and record unresolved errors. Do not force cleanup
   or reset security configuration to make a test appear successful.

The expected installation states and recovery controls are documented in README.md.
No live certification is implied by the local package tests.

## Compression settings

On the Malcolm host, use Compression -> Show Settings to select
Fast (default), Balanced, Maximum or Custom. Save while no job is active.
The policy only affects newly generated GHCR archives and is preserved on updater
reinstallation. See [COMPRESSION.md](../COMPRESSION.md) for the complete settings,
resource limits and measurements.
