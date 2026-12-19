# Storage - Malcolm Updater 0.4.7

## Existing 400 GiB test VM

The expanded test VM is suitable as the initial standard profile. Its actual filesystem availability after the expansion was `/var` 130 GiB free, `/home` 93 GiB free, `/` 25 GiB free; the LVM volume group had about 50.59 GiB unallocated.

| Logical volume | Target size | Purpose |
|---|---:|---|
| main-var | 175 GiB | Docker and containerd storage; host catalog; system data |
| main-home | 100 GiB | release cache, config, persistent job/audit state |
| main-root | 30 GiB | operating system |
| main-tmp | 10 GiB | temporary files |
| main-varlog | 10 GiB | system logs |
| main-vartmp | 10 GiB | temporary files |
| main-varlogaudit | 5.59 GiB | audit logs |
| main-swap | 7.63 GiB | swap |
| free LVM | about 50.59 GiB | further expansion |

Separate OpenSearch/PCAP storage is recommended for growth. If monitoring data is on `/var` or `/home`, it shares the listed capacity; the estimates are not an additional allocation.

## Capacity rules

Default manual target: three update packages, in addition to protected active/rollback packages where distinct. Central cache keeps compressed archives; it need not load every cached version into Docker. Retain active and previous runtime image versions; a staging import may temporarily add one more. Catalog publication copies a sensor archive, so budget a second copy on the catalog filesystem.

- Central cache: 10 GiB free reserve; a new download requires archive bytes plus reserve.
- Runtime: Malcolm 20 GiB reserve; Hedgehog 10 GiB reserve. The preflight estimate is max(40 GiB Malcolm / 8 GiB Hedgehog, 3 x uncompressed outer archive size, 6 x compressed archive size). It is a conservative heuristic and may reject a release that would fit. After image import, check the actual remaining reserve before stopping Malcolm.
- Catalog: 10 GiB reserve, 20 GiB when sharing the standard Docker/containerd filesystem.
- Local application update release workspace: 10 GiB reserve Malcolm / 5 GiB Hedgehog. Operational data, filesystem overhead, temporary workspace and Docker garbage collection affect actual capacity.

## Default paths

- Release cache: `/home/malcolm/.local/share/malcolm-updater/releases/<version>/{malcolm,hedgehog}`.
- Sensor catalog: `/var/lib/malcolm-updater/host/catalog/releases`.
- Job result and cleanup audit: `/home/.malcolm-updater-state` (root, mode 0700).
- Docker runtime: `/var/lib/docker` and standard `/var/lib/containerd`.

## Optional external release cache

First provision an appropriate mounted filesystem. Example: `/srv/malcolm-updater` is an existing mountpoint; the commands below do not partition or format disks. Migrate existing cached releases only with no active updater operations, preserving ownership, hardlinks and permissions. Do not delete the original cache until verification succeeds. This does not move the sensor catalog.

```bash
sudo mountpoint -q /srv/malcolm-updater || exit 1
sudo install -d -m 0750 -o malcolm -g "$(id -gn malcolm)" /srv/malcolm-updater/releases
sudo rsync -aHAX --numeric-ids /home/malcolm/.local/share/malcolm-updater/releases/ /srv/malcolm-updater/releases/
sudo install -d -m 0755 /etc/malcolm-updater
sudo tee /etc/malcolm-updater/storage.json >/dev/null <<'JSON'
{
  "cache_root": "/srv/malcolm-updater/releases",
  "required_mount": "/srv/malcolm-updater",
  "retain_updates": 3
}
JSON
sudo chown root:root /etc/malcolm-updater/storage.json
sudo chmod 0644 /etc/malcolm-updater/storage.json
sudo -u malcolm python3 -B -c 'import sys;sys.path.insert(0,"/opt/malcolm-updater/scripts");from storage_config import settings;print(settings())'
```

Optional `mount_uuid` in JSON pins the expected mounted filesystem UUID; obtain with `findmnt -n -o UUID --mountpoint /srv/malcolm-updater`. If the configured mount is missing or UUID differs, storage actions fail closed rather than deliberately using the underlying root directory. Do not detach mounts during jobs.

## Cleanup

In **System Releases > Storage and Local Releases > Refresh Storage**, the overview distinguishes cached archives, published catalog releases and loaded image tags. Log in as updater-admin to delete. Protected versions and active jobs block deletion. Explicitly selected archives may be removed; configuration backups, application ZIPs, metadata and audit reports are kept. Catalog cleanup is allowed only when no grant, receipt or decision refers to it, and saves the signed envelope to the audit directory. Runtime cleanup uses non-forced `docker image rm` for exact older image references only, excluding active, previous rollback and any container-referenced images. Docker garbage collection may free space asynchronously.

No `docker system prune -a`, no volume pruning, and no direct removal of containerd snapshots. Retention is manual in this version. Maintain recoverable snapshots and monitor free space after each update.

## Controls

Supports capacity management (ISO/IEC 27001:2022 A.8.6), controlled deletion (A.8.10), backups (A.8.13), logging (A.8.15), change management (A.8.32), ISO 9001:2015 8.5.6, NIS2 Article 21(2)(c)/(e), IEC 62443-2-3 patch management and IEC 62443-3-3 SR 7.2/7.3/7.4. These are supporting measures, not a compliance certification.


## 0.4.7 GHCR fallback

See GHCR.md for combined runtime and cache capacity estimates. Generated archives retain the same release cache location and existing manual retention policy.
