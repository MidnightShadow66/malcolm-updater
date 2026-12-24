# How the Malcolm Updater works

## Why it was made

Malcolm and its Hedgehog sensors often run at sites without an internet connection. At those sites, the regular update procedure takes a lot of manual work: the release files have to be brought to every system, and each system is updated separately. For a single sensor this is manageable. For a larger number of sensors, spread over different locations, it quickly becomes difficult to keep everything up to date.

The sites also differ from each other. One Hedgehog is on the local network, another uses a mobile connection with a data limit, and a third may only have a satellite link. Maintenance is often allowed only at agreed times, and sensors in the field are not always reachable.

The Malcolm Updater was made to cover these situations with one method. It is based on four principles:

- **No internet needed at the site.** The release files are placed on Malcolm, and Malcolm distributes them to the Hedgehogs.
- **Suitable for different connections.** Updates can run over a local network, a mobile connection or a satellite link, each with its own speed and data limits.
- **Respect for maintenance windows.** Downloading and installing each have their own permitted times.
- **Resistant to interruptions.** A Hedgehog that has been offline continues where it stopped.

The updater can update only Malcolm, a single Hedgehog, or many Hedgehogs from one place. It is designed for larger numbers of Hedgehogs in the field.

This document describes version 0.9.0. The technical details are in the [functional overview](updater/functional-overview.md).

## Server and client in one package

The updater consists of a server and a client, delivered in one installation file. The installer reads the running profile (`MALCOLM_PROFILE` in `config/process.env`) and sets up the matching role:

- On **Malcolm** it installs the server. The server prepares the releases, stores the rules for each Hedgehog and provides a web page at `/updater/`. Updates of Malcolm itself are also started there.
- On a **Hedgehog** it installs the client. The client asks Malcolm for work, downloads the release, checks it and installs it.

## The Hedgehog always contacts Malcolm

Malcolm never opens a connection to a Hedgehog. About once a minute, the Hedgehog asks Malcolm whether there is work to do.

```mermaid
flowchart LR
  A["Hedgehog on LAN<br/>any time, no limits"] -- "polls, port 8448" --> M["Malcolm<br/>releases, rules, approvals"]
  B["Hedgehog on 4G/5G<br/>at night, monthly data limit"] -- "polls, port 8448" --> M
  C["Hedgehog on satellite<br/>short window, low speed"] -- "polls, port 8448" --> M
```

Sensors are often behind a router or a mobile connection that cannot be reached from outside. Because the Hedgehog starts every connection, no port has to be opened on its side. Only Malcolm listens, on TCP port 8448, and both sides identify themselves with a certificate.

When a Hedgehog is not allowed to download at that moment, Malcolm tells it to wait and when to try again. This is normal behaviour and not an error.

## The steps of an update

1. **Join.** Each Hedgehog is registered once. An eight-digit number is compared on both sides to confirm that it is the right system.
2. **Prepare.** Malcolm collects the images, checks them and signs the release.
3. **Approve the download.** This is done for one Hedgehog or for several at once.
4. **Download.** The release is transferred in blocks of 4 MiB, within the configured times and limits.
5. **Check.** The Hedgehog checks the SHA-256 of the complete file and reports the result to Malcolm.
6. **Approve the installation.** Malcolm signs a job for that specific Hedgehog and version.
7. **Install.** The installation starts within the install window. Afterwards the web page shows the result, including the reason if it failed.

Downloading and installing are separate steps. A download has no effect on the running sensor and can be discarded, while an installation does affect it. When this separation is not needed, **Download & install** combines both in one approval. The check and the install window still apply.

## Updating without internet

For a site without internet, the release files are placed in a folder on Malcolm that is named after the version, for example `/home/malcolm/offline/26.10.0/`. A script collects the required files on a computer that does have internet:

```bash
git clone https://github.com/MidnightShadow66/malcolm-updater.git
cd malcolm-updater/updater
python3 scripts/offline-download.py ./26.10.0 --release 26.10.0 --baseline 26.09.0
```

`--release` is the version to install and `--baseline` is the version that runs now. Both are needed to prepare the update. After the folder has been copied to Malcolm, select **Local directory** as the source on the web page. The remaining steps are the same as with internet. The Hedgehogs receive everything from Malcolm.

The complete list of files and options is in the [installation guide](../INSTALL.md#92-prepare-an-update-without-internet).

## Rules for each Hedgehog

Every Hedgehog can have its own rules, because every site is different. A profile can be shared by a group of similar sensors, and a single Hedgehog can have its own settings. Changes are made on the web page and require no access to the Hedgehog itself.

The following can be set:

- **download times**, by day and hour, also past midnight;
- **install times**, separate from the download times, to match a maintenance window;
- **speed**, in kbit/s or as a percentage of the connection;
- **data limits**, per window, per day and per month, with a configurable start day of the month;
- **priority**, so that the transfer gives way to other traffic on the connection.

Three profiles are included. *Always* is the default and suits a normal LAN: any time and no limits. *4G/5G* and *Satellite* contain only a connection speed, 150 and 100 Mbit/s. The times and limits depend on the site and the contract, and are added by the administrator. Additional profiles can be created, for example for fibre, DSL or a radio link.

The table below shows examples. These values are not defaults.

| Situation | Download | Data limit | Install |
| --- | --- | --- | --- |
| Sensor on the LAN | Any time | None | Any time |
| Remote site on 4G | 22:00–06:00, at 20% of the connection | 10 GB per month | Sunday 02:00–05:00 |
| Ship on satellite | 01:00–04:00, at 2 Mbit/s | 500 MB per night, 5 GB per month | In the agreed maintenance window |

A download that does not fit in one window continues in the next. A ship can therefore collect a release over several nights and install it later, when maintenance is allowed.

All times use Malcolm's time zone. Malcolm also limits its own connection: by default it uses half of the port speed, with at most 32 downloads at the same time.

## When a Hedgehog is offline

One unreachable Hedgehog does not hold up the others. The Hedgehogs do not have to be online at the same time, or at the moment of approval.

| Event | Behaviour |
| --- | --- |
| The connection drops during a download | The download continues from the last checked block. |
| The Hedgehog reboots or loses power during a download | The updater starts automatically and continues from the last checked block. |
| The Hedgehog is offline for a long time | The approval remains available on Malcolm, by default for one week and at most for one year. After that a new approval is needed. |
| Malcolm cannot be reached | The Hedgehog keeps trying, with at most five minutes between attempts. |
| The Hedgehog reboots during an installation | The installation is not resumed automatically. The administrator checks the Hedgehog and decides how to continue. |

## Technology and security

Most of the updater is written in Python. The download client on the Hedgehog is written in Rust, a memory-safe language, because it runs unattended on every sensor and processes data from the network.

Only a small helper runs as root. It has a fixed list of permitted actions, such as firewall rules and time settings. All other parts run as the normal installation user.

- Releases and installation jobs are signed. A Hedgehog does nothing without a valid signature.
- The updater uses its own certificates, separate from the certificates Malcolm uses for log forwarding.
- Port 8448 is closed by default and opens only for the address of a Hedgehog that has joined, or temporarily for a network that is allowed to join.
- Approvals are recorded in a log.

## Current limitations

- **Certificates:** they are valid for one year and are not renewed automatically yet. After that, a Hedgehog can no longer connect. Automatic renewal is planned.
- **Scale:** testing has been done with two Hedgehogs. The design is intended for many more, but this has not been tested yet.
- **Satellite:** the times and limits can be set, but the updater has not been tested on a connection with a long delay. Transfers may be slower than the connection allows.
- **Data limits:** these have not been tested on a real mobile contract yet.
- **Changing addresses:** the firewall rule is tied to one address. A Hedgehog that gets a new public address is blocked until the rule is changed.

Problems and suggestions can be reported as an issue on GitHub.
