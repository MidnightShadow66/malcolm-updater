# Malcolm Update Management (updater 0.9.0)

Malcolm Update Management is the browser interface of `malcolm-updater`: one Linux amd64 package for Malcolm and Hedgehog. System releases only; detection-content distribution is deliberately disabled and removed from the runtime. Existing detection data and native Malcolm feed configuration are not intentionally deleted. The primary container is `malcolm-updater-1`, in a separate `updater-malcolm` or `updater-hedgehog` project. This is an test environment package, not an unattended production rollout.

## Installation and access

Follow [the operations guide](references/OPERATIONS.md) for clean upstream-configured VMs and certificate enrollment. On an existing installation, ensure no management job or transfer is active, verify the external checksum of `malcolm-updater-0.9.0-install.run`, then run it as root with `bash`; it checks its own payload, installs or upgrades for the role it finds (Malcolm or Hedgehog) and on Malcolm also runs `install-web.sh`. No backup is made. The updater itself may briefly restart when its package is updated; it must not restart during a Malcolm application update. Existing state, certificates, release archives and approvals are retained.

Use the complete 0.9.0 package for a clean snapshot or an update from 0.5.0 through 0.7.17. Run the installers as root (via `su -`); afterwards only the privileged helper `malcolm-updater-priv` runs as root, everything else runs as the installation user. Installing the updater package does not select or install a new Malcolm application release. See "0.9 at a glance" in the operations guide for *Download & install* on Hedgehogs, *Prepare & Install Malcolm* and the interface changes, and "0.7 at a glance" for the firewall, enrollment, time, transfer-window, TCP-LP and transfer-protocol changes.

The sole external management URL is `https://MALCOLM_IP/updater/` on TCP 443. Malcolm nginx terminates TLS and applies its existing authentication; the separate `updater-admin` login is still required for management API data and actions. The host backend (`malcolm-updater-web`, running as the Malcolm installation user) listens exclusively on `/run/malcolm-updater-proxy/web.sock` (mode 0660, nginx worker group). `install-web.sh` installs the route from the current image's nginx configuration, validates it and recreates only nginx-proxy. The web page is temporarily unavailable while Malcolm nginx is stopped, but the management worker, upgrade job and transfer service remain independent. The browser reconnects automatically; idle polling is 30 seconds, active/reconnect polling is 5 seconds. Authenticated status and target snapshots are cached briefly and invalidated around mutations. Writes always validate current state. The local Compose route mounts are retained during subsequent releases; the target nginx configuration is rendered from the actual new local image before stopping Malcolm. Unknown nginx layouts/custom configurations block automatic replacement rather than silently overwrite them.

## Release workflow and configuration preservation

1. Refresh Releases, select the source and a newer target release.
2. Prepare Malcolm Release; review readiness, integrity and the configuration plan.
3. Install Malcolm Release; approve in the modal. Normal approved installation requires no terminal answers.
4. Observe Progress & Status and the persistent release/runtime report.

The source, local and target Compose documents are merged semantically. Independent changes to mappings and unambiguously keyed ports, mounts, environment and labels are combined. Different changes to the same value or ambiguous lists block the upgrade. Reports show the conflicting key and redact potentially sensitive values. The actual Compose parser validates the staged result without resolving target ENV files before migration. Before transferring images, Prepare verifies the application ZIPs, validates staged Compose and backs up existing ENV assignments and binds a schema-2 plan to that backup, official migration inputs, target scripts and reviewed Compose configuration. Preparation rechecks the same plan after the archive is verified. Install consumes the reviewed plan and rejects changed inputs. Native Malcolm scripts perform the live ENV migration; the updater verifies supported original values, exact official transformations, new defaults and required files against the plan. Unexplained changes block completion rather than trigger automatic restoration. Reviewed Compose values are checked after migration and after startup. Final runtime checks also require matching images, services and the Compose-resolved environment in the actual containers.

Prepare Malcolm Release requires a target newer than the running Malcolm version. For an already running selected version, use the verification actions. Configuration verification requires a valid schema-2 checkpoint; a historical 0.5.0 audit needs the separate read-only recovery procedure in the operations guide.

## Compression and layout

Fast uses XZ level 3 and up to 75% of logical CPUs. Click Compression → Show Settings to change the profile or set custom worker/memory limits. Existing verified archives are reused. The compact interface has Light, Dark Blue and Dark Green themes, persisted per browser. The fixed-height progress log and Copy Log remain available.

## Independent transfer service

The sender runs in a distinct Compose project with no Docker socket and has a higher relative CPU share. Before stopping Malcolm, the installer checks the updater project, container state and transfer port; the same container identity/start time/restart count is verified immediately after shutdown and after startup. Manifest locks protect an in-flight request/chunk against catalogue deletion; the systems table identifies a live chunk where observed. Existing approval and receipt protection remains. The backend and transfer service do not depend on Malcolm nginx; the public HTTPS path does. Host shutdown or Docker daemon failure still affects the containers. Management commands still use the host's privileged management service and Malcolm/sensor Docker access; privilege redesign is not complete.

## Startup and recovery

Updater-owned ENV files are repaired to the installation user and mode 0600.
Other ENV ownership problems block the upgrade rather than trigger recursive chown.
Malcolm starts noninteractively, using its native `scripts/start --quiet` command.
Runtime validation uses expected Compose services and replicas, target image tags,
local image IDs, container running states, and configured healthchecks. The startup
timeout defaults to 900 seconds, and a longer declared healthcheck grace period
can extend the effective deadline. Services without a configured healthcheck are
reported as running, not healthy. Logstash pipeline/API checks and authenticated
OpenSearch cluster/index queries are included. Event counters and document counts
are evidence of observed activity, not proof of end-to-end fresh ingestion. NetBox
API probing is advisory; its configured Docker healthcheck is still mandatory.
No test events are injected. A failed runtime check must not mark the installation
as completed.

`Verify Configuration` and `Verify Runtime` produce separate evidence without
changing installation acceptance. `Verify Installation` requires a matching
schema-2 migration checkpoint, validates configuration before and after runtime
checks, and rechecks the updater lifecycle evidence. A legacy schema-1 audit must
first receive an explicit read-only configuration recovery plan. Combined
verification of such a plan can report `CONFIGURATION AND RUNTIME VERIFIED`, with
`HISTORICAL MIGRATION NOT ASSESSED`; it never retrospectively approves the old
installation or reconstructs missing lifecycle/data-migration evidence.
`Retry Start & Verify` is available only for a matching verified upgrade checkpoint,
not a historical recovery plan. Do not retry an installation or restart services
while another job is active. Reports remain in the per-release directory; View
Audit and Download Audit expose only allowlisted reports without values.

## Modal decisions

There is no permanent terminal response field. The web interface supports structured
job-specific decisions and records the authenticated administrator's response in an
audit trail. A pending question survives page reload/disconnection while the job is
active, and no response is automatically approved. Arbitrary prompts are not exposed
as generic terminal input. Unexpected interactive prompts abort; use the documented
CLI procedure when necessary. Web SSH jobs require a previously trusted host key,
key-based noninteractive SSH and noninteractive sudo where required. The CLI remains
available for interactive enrollment/SSH workflows.

## Language and limitations

The updater-owned interface, CLI diagnostics, audit reports and package
documentation use English. Existing stored reports are not rewritten. Upstream
Malcolm, Docker, OS and third-party messages may retain their original language. Live Malcolm/Hedgehog and browser integration
must be validated in a test environment. The release build supports a source-built transfer binary. Check BUILD-PROVENANCE.json in the installed package for its actual origin. The The compatibility package inherits the exact checksum-verified 0.5.0 agent binary and image config/layer, originally reused from 0.4.18 Hotfix 2; no fresh Rust build is claimed.

### Progress & Status log

The log has a fixed 352px height and scrolls independently. It follows new output only while at the bottom. Copy Log copies the currently available action log, including lines outside the visible scroll area. It does not retrieve the full historical log.
