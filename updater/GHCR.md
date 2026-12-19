# GHCR fallback - 0.4.7

## Acquisition

Choose a release in the existing Releases panel. GitHub archive means an amd64 archive name was found in GitHub metadata, not that downloading has been tested. GHCR check required means no matching official archive was found; the actual image availability is checked when preparation starts. Use Download Malcolm release or Prepare sensor release to test without stopping the stack. The application ZIP and current-version baseline still require the official GitHub SHA-256 metadata. No cross-repository substitution of release ZIPs is attempted.

Online preparation uses the existing official archive path when available. If no matching image assets exist, the updater extracts the selected official ZIP into a temporary workspace, copies missing dotenv templates, resolves its Compose image references for the requested profile, and checks that all references are version-specific Malcolm GHCR images. It resolves the public GHCR tag to a linux/amd64 manifest, verifies manifest/config digest and platform, pulls the pinned manifest, verifies the local image ID, and applies the original tag only if there is no conflicting local image. The existing local Docker cache is reused. Docker save streams directly through xz; the resulting tar, config IDs and SHA-256 are checked before the archive is published.

The generated archive uses the existing canonical aliases and Hedgehog distribution filename contract. `registry-build.json` records the registry manifest and config digests, original references, archive checksum and ZIP checksum. This is local provenance, not an upstream publisher signature. The existing sensor catalog signs the locally generated archive checksum using the existing host key and distributes via the existing authenticated transfer protocol. No signing or enrollment keys are changed by this build.

An interrupted Docker pull can reuse completed layers on a subsequent preparation. This is not guaranteed byte-level resume of an in-flight layer, nor does it implement a separate GHCR bandwidth policy. A verified generated archive can be reused without downloading its images again, but the online resolver still obtains GitHub metadata. Offline source mode does not contact GHCR. Existing locally generated archives are intended to be reused in the online cache; portable offline import of GHCR-generated bundles is not implemented.

## Storage

Keep 20 GiB runtime reserve and 10 GiB release reserve. GHCR preflight conservatively estimates 5x missing compressed layer bytes for runtime storage and 2x total compressed layer bytes for the archive workspace, plus reserves; shared filesystems combine estimates. The actual requirement depends on compression ratios, Docker storage driver, existing layers and filesystem usage. The checks are not a hard quota. Existing install preflight is still applied. The archive is streamed without a second uncompressed tar. The host catalog needs extra space for a sensor archive copy.

The Storage panel identifies locally generated archives. Unused image versions, including prepared future versions, may be removed using the existing non-forced targeted image deletion; active and rollback images and images used by containers remain protected. Remove unused runtime tags first if their archive is protected by runtime presence. Digest references may keep some layers allocated until Docker garbage collection or separately managed removal. Reports and provenance records are retained. Existing manual retention policy is unchanged.

## Acceptance tests

1. Install on the Malcolm test host with no upgrade active and a VM snapshot available.
2. Refresh Releases; 26.08.0 should indicate GHCR check required if metadata is unchanged.
3. Prepare Malcolm 26.08.0 without installation. Confirm all GHCR manifest checks, platform, digest, archive validation and registry-build.json. Confirm the running stack remains up.
4. Repeat preparation: expect archive cache reuse. Test an official archive (26.09.0 or 26.10.0) separately.
5. Prepare Hedgehog 26.08.0, check signed catalog publication, grant and transfer to a test sensor. Compare the received checksum and install only on a compatible older sensor with approved snapshot.
6. Interrupt a pull, retry, test insufficient storage, missing external mount and missing GHCR image. Verify no stack stop in preparation.
7. Delete an unused prepared release and verify active and rollback protection, reports retained and actual freed space.

No live GHCR, Docker daemon, Proxmox or sensor integration test was available during this build. Historical release compatibility beyond metadata and fixture tests is not certified. If the selected release ZIP cannot resolve Compose with its supplied templates, preparation fails safely and reports the error. An older release may have unavailable registry tags; it is not advertised as verified until the registry checks complete.

## Compression policy (0.4.15)

The default local archive compressor is XZ level 3 with up to 75% of available
logical CPUs, constrained by a resource-aware memory budget and lower CPU priority.
The management interface also offers Balanced, Maximum and Custom profiles.
See [COMPRESSION.md](COMPRESSION.md). Verified local archives and upstream assets
are not recompressed. All previous integrity gates remain in place.
