# Malcolm Updater 0.5.3 verification

## Reproduced failure

Updater 0.5.2 accepted Malcolm 26.08.0 as a source of assets, retrieved and
validated the images, and only then rejected the native migration implementation
because the planner required the 26.10 behavior. The web bridge also displayed
the failing worker's full command line after the worker had printed the cause.

## Verification performed

The source gate passed with 269 updater tests discovered, 7 skipped for environment
capabilities, and 8 packaging tests passed. Black 24.10.0, JavaScript regressions
and shell syntax checks also passed.

- The exact tagged 26.06.1 and 26.08.0 configuration fixtures produce a
  reviewable, revalidatable migration plan for Malcolm and Hedgehog profiles.
  The test preserves a synthetic local ENV assignment and confirms the older
  native semantics were selected. The native oracle runs the reviewed code in
  an isolated subprocess and compares each migration pass.
- The six forward pairs across the 26.06.1, 26.07.0, 26.08.0 and 26.09.0
  fixture snapshots matched the native migration simulation for the tested
  default configurations. The existing 26.10 target fixture matrix remains
  covered by the Python suite.
- A synthetic explicit empty mapping that the older native code skips blocks
  preparation. Unrecognized native functions and differences between the model
  and native oracle still block preparation.
- Worker tests verify that a configuration failure records BLOCKED and skips
  image download, and that successful preparation validates the same review
  again after verifying the images and before publishing readiness.
- Source packaging checks verify the pinned 0.5.2 archive, internal checksum
  inventory, and inherited executable, image configuration and layer. The
  separate deployment package uses the updated Python and web code and the
  same transfer image contents with a new tag.
- The inherited 0.5.2 transfer package passed 12 process-level tests with
  ephemeral mTLS credentials. The transfer image bytes are pinned in 0.5.3.
  The lock regression now allows bounded time for the server to release its
  lock after the client reads the last TLS byte. It still checks that deletion
  is blocked during transfer.

## Limitations

This environment has no Docker daemon or mounted Malcolm VM. The complete
upgrade, service health, actual Compose parsing for the user installation,
and browser execution against the restored snapshot require validation in a test environment.
The test configurations use public fixtures and synthetic local settings.
Configuration test results cannot establish runtime compatibility.
