# Archive compression

Malcolm Updater 0.4.15 uses the XZ archive format for compatibility with the
existing offline update and Hedgehog transfer workflow. The new policy applies
to locally generated GHCR archives, not upstream release assets, existing verified
archives, or a job that is already running. Settings are read at the beginning of
compression. Existing verified archives continue to be reused without re-encoding.

## Management interface

Open System Releases, then Compression → Show Settings. Sign in as updater-admin to
save settings. Changes are rejected while a web-managed update job is running.
The setting persists in `/etc/malcolm-updater/compression.json` (root-owned, 0644).
The administrator action is recorded in `/home/.malcolm-updater-state/decisions.jsonl`.

| Profile | XZ preset | Maximum workers |
|---|---:|---:|
| Fast (default) | 3 | 75% of available logical CPUs |
| Balanced | 6 | 50% |
| Maximum | 9 | 75% |
| Custom | 0–9 | 1–256, or 0 for automatic (75%) |

Worker limits are rounded down, with a minimum of one, and are bounded by CPU
affinity and visible cgroup v2 CPU quotas (fractional quotas rounded up). The XZ
process uses `nice -n 10` so that active monitoring workloads have higher priority.
The selected worker count is not a hard CPU-utilization quota; XZ can create
additional helper threads. Docker save and disk I/O may still limit throughput.

The automatic XZ compression memory limit is 25% of currently available memory,
up to 4096 MiB. Custom limits range from 64 to 65536 MiB, or 0 for automatic,
and are clamped to half of current available memory. Visible cgroup v2 memory
headroom is included. Insufficient memory (less than 64 MiB allowed) prevents
compression. XZ may reduce its worker count or preset to fit the limit. The limit
controls XZ, not total Docker or operating system memory. Resource budgets are
estimated at job start and do not continuously adapt to changing host load.

Example for 8 logical CPUs and at least 16 GiB available memory:

```bash
nice -n 10 xz -T6 -3 --memlimit-compress=4096MiB -c
```

XZ 5.4 or newer is required for the multithreaded decoder options. Parallel
archive verification uses the selected maximum workers and an explicit parallel
decoder buffering limit; this does not impose a hard decoder memory cap that
would reject existing high-preset archives. The native Docker image load command
is unchanged. SHA-256, full XZ stream verification, tar layout validation, pinned
config digest verification, storage reserve and archive provenance checks remain.
No uncompressed intermediate tar is written to disk.

## Progress and comparison

The release table displays average input and output MiB/s since compression
started, cumulative output/input ratio (provisional while bytes are buffered),
compressor process average CPU usage (100% means one logical CPU), archive size,
requested XZ preset, maximum workers and memory limit. A missing CPU value is
shown as a dash; this can happen when the XZ process has already ended. The
observed XZ worker count may be lower than the configured maximum.

For a live comparison, generate the same image set from scratch on the same
hardware with the old and new settings, record elapsed wall-clock time, input
bytes, output bytes, archive SHA-256 and final size. Do not remove active or
rollback releases just to benchmark. If a valid existing archive is reused,
there is no compression benchmark. Fast may produce a larger archive and use
more transfer bandwidth; choose Balanced or Maximum for bandwidth-constrained
links after measuring actual archive size. Local tests do not establish live
Malcolm throughput or resource impact.
