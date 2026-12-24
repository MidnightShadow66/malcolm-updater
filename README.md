# Malcolm Updater

Offline update management for [Malcolm](https://github.com/idaholab/Malcolm) and its Hedgehog sensors.

- Updates Malcolm itself and distributes signed releases to Hedgehogs over mutual TLS (TCP 8448).
- Separate operator approval for download and installation; SHA-256 verified before installation.
- Per-Hedgehog or per-profile transfer windows, bandwidth and data limits.
- Web UI behind Malcolm's nginx at `https://<malcolm>/updater/`.

## Install

Download `malcolm-updater-<version>-install.run` and its `.sha256` from the Releases page, then as root:

    sha256sum -c malcolm-updater-<version>-install.run.sha256
    bash malcolm-updater-<version>-install.run

The same file installs and upgrades on Malcolm and on a Hedgehog that has joined. A new Hedgehog
joins once with `--join /path/to/malcolm-profile.json` (downloaded from the UI).

## Documentation

- [How it works](docs/how-it-works.md): why the updater was made and what it does. Start here for an overview.
- [Installation guide](INSTALL.md): step by step, from installing to updating.
- [Updating without internet](INSTALL.md#92-prepare-an-update-without-internet): which files you need and where to put them.
- [Operations guide](updater/references/OPERATIONS.md) and [functional overview](docs/updater/functional-overview.md): technical details.

## Status

Tested on a test environment with Malcolm and two Hedgehogs. Provided as is, without warranty.

## License

Apache License 2.0. See `LICENSE` and `NOTICE`.
