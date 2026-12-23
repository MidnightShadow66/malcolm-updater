# How the Malcolm Updater works, and why I made it

## Why I made this

If you run Malcolm with Hedgehogs at a site without internet, you probably know the problem. Updating works, but it's a lot of handwork. You bring the files to every system and go through the procedure on each one. With one sensor that's fine. With a whole set of them in the field, it quickly becomes difficult.

That's where this tool came from. I wanted one way of updating that works for as many situations as possible:

- **No internet at the site.** You put the release files on Malcolm, and Malcolm passes them on to the Hedgehogs.
- **Any kind of line.** The local network, a mobile connection with a data limit, or even a satellite link.
- **Interruptions don't matter much.** A Hedgehog can be gone for a while. When it's back, it picks up where it left off.

You can use it to update just Malcolm, one Hedgehog, or a whole group of them. I made it with many Hedgehogs in the field in mind.

This is about version 0.9.0. I kept it practical. If you want all the technical details, have a look at the [functional overview](updater/functional-overview.md).

## Server and client in one

It's a server and a client, but you only need one file. The installer looks at the profile that is running (`MALCOLM_PROFILE` in `config/process.env`) and knows what to do:

- On **Malcolm** it becomes the server. It prepares the releases, keeps the rules for each Hedgehog, and gives you a web page at `/updater/`. Malcolm itself is updated from there too.
- On a **Hedgehog** it becomes the client. It asks Malcolm if there is something to do, downloads it, checks it and installs it.

## The Hedgehog always asks

Malcolm never connects to a Hedgehog. It's always the other way around: about once a minute, the Hedgehog asks Malcolm if there's work.

```mermaid
flowchart LR
  A["Hedgehog on LAN<br/>any time, no limits"] -- "asks, port 8448" --> M["Malcolm<br/>releases, rules, approvals"]
  B["Hedgehog on 4G/5G<br/>at night, monthly data limit"] -- "asks, port 8448" --> M
  C["Hedgehog on satellite<br/>short window, low speed"] -- "asks, port 8448" --> M
```

I chose this because sensors are often behind a router or a mobile connection that you can't reach from outside. This way you don't have to open anything on the Hedgehog's side. Only Malcolm listens, on TCP port 8448, and both sides have to show their certificate.

If a Hedgehog isn't allowed to download at that moment, Malcolm tells it to wait and when to try again. That's not an error, just waiting.

## What an update looks like

1. **Join.** You do this once per Hedgehog. You compare an eight-digit number on both screens, so you know you have the right one.
2. **Prepare.** Malcolm collects the images, checks them and signs the release.
3. **Approve the download.** For one Hedgehog, or for several at once.
4. **Download.** In blocks of 4 MiB, within the times and limits you set.
5. **Check.** The Hedgehog checks the SHA-256 of the whole file and tells Malcolm it's fine.
6. **Approve the installation.** Malcolm signs a job for exactly that Hedgehog and that version.
7. **Install.** Within the install window. Afterwards you see if it worked, and if not, why.

I kept downloading and installing apart on purpose. A download does no harm and you can throw it away. An installation touches a running sensor. If you don't need that separation, use **Download & install**. That's one approval for both, and the check and the install window still apply.

## No internet at all

For this you make a folder on Malcolm with the version number, for example `/home/malcolm/offline/26.10.0/`, and put the release files in it. Which files you need is quite precise, so I added a script that collects them for you on a computer that does have internet:

```bash
git clone https://github.com/MidnightShadow66/malcolm-updater.git
cd malcolm-updater/updater
python3 scripts/offline-download.py ./26.10.0 --release 26.10.0 --baseline 26.09.0
```

`--release` is where you want to go, and `--baseline` is what runs now. Don't forget that last one, the update can't be prepared without it. Copy the folder to Malcolm, choose **Local directory** as the source in the web page, and the rest is the same as with internet. The Hedgehogs get everything from Malcolm.

The full list of files and all the options are in the [installation guide](../INSTALL.md#92-prepare-an-update-without-internet).

## Your own rules for each Hedgehog

This is the part I find most useful. Every site is different, so every Hedgehog can have its own rules. You can use a profile for a group of similar sensors, or set something special for just one. You change it in the web page and don't have to touch the Hedgehog.

You can set:

- **when it may download**, by day and time, also past midnight;
- **when it may install**, separate from the download times, so it fits your maintenance window;
- **how fast**, in kbit/s or as a percentage of the line;
- **how much data**, per window, per day and per month, with your own start day for the month;
- whether it should **give way to other traffic** on the line.

There are three profiles to start with. *Always* is the default and fits a normal LAN: any time, no limits. *4G/5G* and *Satellite* only have a line speed filled in, 150 and 100 Mbit/s. You add the times and limits yourself, because I can't know your contract. You can also make your own profiles, for fibre, DSL or a radio link for example.

To give you an idea (these are examples, not defaults):

| Situation | Download | Data limit | Install |
| --- | --- | --- | --- |
| Sensor on the LAN | Any time | None | Any time |
| Remote site on 4G | 22:00–06:00, at 20% of the line | 10 GB per month | Sunday 02:00–05:00 |
| Ship on satellite | 01:00–04:00, at 2 Mbit/s | 500 MB per night, 5 GB per month | In the agreed maintenance window |

If a download doesn't fit in one night, it continues the next. So the ship can take several nights to collect the release, and install it later when that suits.

All times are in Malcolm's time zone. Malcolm also keeps an eye on its own line: by default it uses half of the port speed, with at most 32 downloads at the same time.

## When a Hedgehog is offline

In the field things go wrong, so I didn't want one missing Hedgehog to stop the rest. They don't have to be online at the same time, and not at the moment you approve something either.

| What happens | What the updater does |
| --- | --- |
| The connection drops during a download | It continues from the last block that was checked. |
| The Hedgehog reboots or loses power during a download | It starts by itself and continues from the last checked block. |
| The Hedgehog is offline for a long time | Your approval waits on Malcolm, a week by default and up to a year if you want. After that you approve it again. |
| Malcolm can't be reached | The Hedgehog keeps trying, at most five minutes apart. |
| The Hedgehog reboots during an installation | It doesn't just carry on. You check the Hedgehog first and then decide. |

## What's inside

Most of it is Python. The part that downloads on the Hedgehog is written in Rust. It runs unattended on every sensor and handles data from the network, so I wanted something safe there.

Only a small helper runs as root, with a fixed list of things it may do, such as firewall rules and time settings. The rest runs as the normal installation user.

About security, in short:

- Releases and installation jobs are signed. A Hedgehog does nothing without a valid signature.
- The updater has its own certificates, separate from the ones Malcolm uses for log forwarding.
- Port 8448 is closed, and only opens for the address of a Hedgehog that has joined.
- What you approve is kept in a log.

## What it can't do yet

I'd rather tell you now than have you find out later:

- **Certificates last one year and don't renew themselves yet.** After that a Hedgehog can't connect any more. Automatic renewal is the next thing I want to add.
- **I tested with two Hedgehogs.** It's meant for many more, but I haven't been able to try that yet.
- **Satellite isn't tested.** You can set the times and limits, but I haven't tried it on a line with a long delay. It will probably be slower there than it could be.
- **Data limits aren't tested on a real mobile contract yet.**
- **A changing address is a problem.** The firewall rule belongs to one address, so a Hedgehog that gets a new public address is blocked until you change the rule.

If you try it and something doesn't work, or you're missing something, please let me know through an issue. That helps me a lot.
