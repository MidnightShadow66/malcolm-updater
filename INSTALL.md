# Malcolm Update Management 0.9.0: installation guide

This guide is for people who copy and paste commands. Do each step in order.
After each step, check the line **What you should see**.

Example addresses in this guide. Replace them with your own.

| Machine | Address | Name |
|---|---|---|
| Malcolm | 192.0.2.5 | malcolm.example.org |
| Hedgehog 1 | 192.0.2.6 | hedgehog1.example.org |
| Hedgehog 2 | 192.0.2.7 | hedgehog2.example.org |
| Time server (NTP) | 192.0.2.123 | |
| Hedgehog network | 192.0.2.0/24 | |

---

## 1. What it is

- Malcolm Update Management updates Malcolm and its Hedgehogs from one web page.
- Malcolm downloads and checks each release. Hedgehogs then fetch the release from Malcolm. Hedgehogs never fetch updates from the internet.
- You approve every Hedgehog update. You can approve the download and the installation one by one, or both at once with **Download & install**.
- You can limit when and how fast Hedgehogs download and install (windows and limits).

**What you should see:** nothing yet. Read on.

---

## 2. What you need

- Root access through `su -` on Malcolm and on every Hedgehog. Do not use `sudo`. The installer does not use it.
- Malcolm is already installed, configured and running, in `/home/malcolm/Malcolm`.
- Each Hedgehog is already installed and configured, in `/home/sensor/Malcolm`.
- All machines are Linux amd64 (x86_64). Other systems are refused.
- The two files:
  - `malcolm-updater-0.9.0-install.run`
  - `malcolm-updater-0.9.0-install.run.sha256`
- Make sure no Malcolm update job and no Hedgehog download is running when you install or upgrade.
- Make a VM snapshot or backup first. The installer makes no backup.

**What you should see:** you have both files in one folder on your own computer, and you can log in to each machine.

---

## 3. Check the download

Open a terminal in the folder with the two files. Run:

```bash
sha256sum -c malcolm-updater-0.9.0-install.run.sha256
```

**What you should see:** `malcolm-updater-0.9.0-install.run: OK`. If you see `FAILED`, stop. Get the files again.

You can also let the file check itself. This does not install anything:

```bash
bash malcolm-updater-0.9.0-install.run --verify-only
```

**What you should see:** `Malcolm Updater 0.9.0 package verified.`

---

## 4. Copy the files to Malcolm and the Hedgehogs

The examples use the account `malcolm` on Malcolm and `sensor` on the Hedgehogs. Use your own account names if they differ.

Copy the installer to Malcolm:

```bash
scp malcolm-updater-0.9.0-install.run malcolm-updater-0.9.0-install.run.sha256 malcolm@malcolm.example.org:/tmp/
```

**What you should see:** two lines with the file names and `100%`.

Copy the installer to Hedgehog 1:

```bash
scp malcolm-updater-0.9.0-install.run malcolm-updater-0.9.0-install.run.sha256 sensor@hedgehog1.example.org:/tmp/
```

**What you should see:** two lines with the file names and `100%`.

Copy the installer to Hedgehog 2:

```bash
scp malcolm-updater-0.9.0-install.run malcolm-updater-0.9.0-install.run.sha256 sensor@hedgehog2.example.org:/tmp/
```

**What you should see:** two lines with the file names and `100%`.

Do not install on the Hedgehogs yet. Malcolm comes first (step 5). The Hedgehogs join in step 8.

---

## 5. Install on Malcolm

### 5.1 Log in and become root

Log in to Malcolm:

```bash
ssh malcolm@malcolm.example.org
```

**What you should see:** a prompt on Malcolm.

Become root:

```bash
su -
```

**What you should see:** a password question. Type the root password. The prompt ends with `#`.

Go to the folder with the files:

```bash
cd /tmp
```

**What you should see:** no output.

Check the file again on Malcolm:

```bash
sha256sum -c malcolm-updater-0.9.0-install.run.sha256
```

**What you should see:** `malcolm-updater-0.9.0-install.run: OK`.

### 5.2 Installer options

The same file installs and upgrades. It finds out by itself whether the machine is Malcolm or a Hedgehog. It reads this from `config/process.env`.

| Option | What it does | Use it on |
|---|---|---|
| `--ntp SERVERS` | Sets the time servers (NTP). Give one or more, separated by commas, for example `192.0.2.123`. The updater writes them in its own block in `/etc/ntpsec/ntp.conf`. | Malcolm |
| `--ntp-replace` | Turns off the other `server` and `pool` lines in `ntp.conf`, so only your servers are used. Use it only together with `--ntp`. | Malcolm |
| `--timezone ZONE` | Sets the time zone of the machine, for example `Europe/Amsterdam`. All times and windows in the web page use Malcolm's time zone. | Malcolm |
| `--join PROFILE` | First installation on a new Hedgehog. It joins Malcolm with the trust profile file. The old name `--enroll-profile` still works. Not for Malcolm. No other time options are allowed with it. | New Hedgehog |
| `--root DIR` | Names the Malcolm folder when it is not `/home/malcolm/Malcolm` or `/home/sensor/Malcolm`. | Only if needed |
| `--verify-only` | Only checks the file. Installs nothing. | Anywhere |

Leave out `--ntp` and `--timezone` to keep the current time settings. You can also change time settings later in the web page (step 7).

### 5.3 Run the installer

Example with a time server and a time zone:

```bash
bash malcolm-updater-0.9.0-install.run --ntp 192.0.2.123 --timezone Europe/Amsterdam
```

Or, if you want only your own time server and no other servers:

```bash
bash malcolm-updater-0.9.0-install.run --ntp 192.0.2.123 --ntp-replace --timezone Europe/Amsterdam
```

Run only one of the two commands above.

**What you should see:**

- On a first installation, the question `Set password for updater-admin:`.
- Then `Repeat password:`.
- At the end: `Malcolm Updater 0.9.0 installed on <name> (malcolm).`

### 5.4 The `updater-admin` password

- The web page has its own account: `updater-admin`.
- On a first installation the installer asks you to type a new password. It must be at least 12 characters.
- The password is never shown. Nothing is printed while you type. Write it down in a safe place.
- On an upgrade the existing password stays. You are not asked again.
- To set a new password later, run as root on Malcolm:

```bash
/opt/malcolm-updater/install-web.sh --reset-password
```

**What you should see:** `Set password for updater-admin:` and `Repeat password:`. The web page is away for a short moment, because Malcolm's nginx restarts.

### 5.5 Check the version

```bash
cat /opt/malcolm-updater/VERSION
```

**What you should see:** `0.9.0`.

```bash
docker ps -a --filter name=malcolm-updater --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}'
```

**What you should see:** a line with `malcolm-updater-1`, `malcolm-updater:0.9.0-local` and `Up`.

---

## 6. Open the web page

1. In your browser, open: `https://malcolm.example.org/updater/` (or `https://192.0.2.5/updater/`).
2. First sign in to Malcolm, as you always do. This is Malcolm's own sign-in.
3. Then you see **Administrator sign-in**. The account is already filled in: `updater-admin`.
4. Type the password from step 5.4 and click **Sign in**.

**What you should see:** the page **Malcolm Update Management**, with the tabs Malcolm, Hedgehogs, Storage, Settings and Activity.

### Certificate warning

- The page uses Malcolm's own HTTPS certificate. The updater does not add a certificate of its own.
- If your browser warns about the certificate, Malcolm uses a certificate your browser does not trust (often Malcolm's own self-made certificate).
- Ask your administrator if this is expected. Check that the address in the browser is really your Malcolm.
- Only then continue to the page. A better fix is to give Malcolm a certificate your organisation trusts.

**What you should see:** after you accept, the sign-in page.

---

## 7. Settings to review first

Open the **Settings** tab. Change the values. Then click **Save settings** at the top. Time, uplink and joining are saved together with that one button.

### Time

| Setting | What it means | Safe starting value |
|---|---|---|
| Time zone | All times, windows and logs use this zone. | Your local zone, for example `Europe/Amsterdam`. Default is `UTC`. |
| NTP servers (comma separated) | Time servers for Malcolm. | `192.0.2.123` |
| Disable other server/pool lines in ntp.conf | Use only your servers. | Off (default). Turn on only if other servers are not reachable. |
| Malcolm serves time to Hedgehogs | Hedgehogs use Malcolm as their first time source, then the same servers. | On (default). |

### Malcolm uplink

| Setting | What it means | Safe starting value |
|---|---|---|
| Share for updates (%) | How much of Malcolm's network link updates may use. 1 to 100. | `50` (default). |
| Link capacity | The speed of Malcolm's link: the measured port speed, or set by hand in kbit/s. | **Port speed** (default). |
| Simultaneous transfers | How many Hedgehogs may download at the same time. 1 to 128. | `32` (default). |
| Lowest priority on this interface (traffic shaping) | Extra low priority for update traffic. Not tested yet. | Off (default). |

### Joining

| Setting | What it means | Safe starting value |
|---|---|---|
| Networks allowed to ask to join (comma separated) | Networks from which Hedgehogs may ask to join while the join window is open. | Empty (default), or only your Hedgehog network, for example `192.0.2.0/24`. |
| Join window length | How long the join window stays open. 15 minutes, 30 minutes or 2 hours. | `30 minutes` (default). |

### Firewall on TCP 8448

- Here you only look. You do not change anything.
- Port 8448 is closed by default. The updater opens it only for each Hedgehog that joined, and closes it again when you remove that Hedgehog.
- The updater changes only its own rules. Their label starts with `malcolm-updater:`. Your other rules stay.

### Transfer profiles (windows and limits)

A transfer profile says **when** and **how fast** Hedgehogs may download and install. Built-in profiles:

| Profile | Meaning |
|---|---|
| Always | Default. Always allowed, no limits. |
| 4G/5G | For a 4G/5G link (150 Mbit/s). |
| Satellite | For a satellite link (100 Mbit/s). |

Click a profile, or **New profile**, to open the editor. There you set:

| Setting | What it means | Safe starting value |
|---|---|---|
| + Download window | Days and times when downloading is allowed. Windows may cross midnight. | For a slow link: nights only. For a LAN: keep **Always**. |
| + Install window | Days and times when the Hedgehog may install (it restarts then). | A quiet time, for example a night in the week. |
| Max rate | Speed limit per window, in kbit/s or % of the link. | A part of the link, for example 50 %. |
| MB per window | Data limit per window. | Empty or 0 unless your link has a data cap. |
| Link type | Icon in the Hedgehog list (LAN, Fibre, DSL/Cable, 4G/5G, Satellite, Radio link). | The real link type. |
| Link capacity kbit/s | Speed of the Hedgehog's link. 0 = measure automatically. | `0`. |
| MB per day / MB per month | Data limits. 0 = none. | `0`, unless your link has a data cap. |
| Month starts on day | First day of your billing month. | The day your data plan starts. |
| Yield to other traffic on the link | Updates give way to other traffic (TCP-LP). | On for slow or shared links. |
| Mark as low priority (DSCP CS1) | Marks update packets as low priority. Works only if your network uses DSCP. | Off unless your network uses it. |
| Keep the previous version's images for rollback | Keeps old images on the Hedgehog. | On if the Hedgehog has enough disk space. |
| Delete the downloaded archive once the installation is verified | Frees disk space after a good installation. | On if disk space is low. |

Notes:

- Times are Malcolm's time.
- Changing a built-in profile stores your own copy. **Reset** brings back the default.
- A Hedgehog follows a profile, or has its own windows and limits (**Custom**).

### Compression of prepared archives

- Click **Show Settings** to see it.
- Profiles: Fast, Balanced, Maximum, Custom.
- Safe starting value: **Fast** (default).

**What you should see:** after **Save settings**, a short message next to the button and no red error box.

---

## 8. Let a Hedgehog join

"Join" means: the Hedgehog and Malcolm learn to trust each other. You do this once per Hedgehog.

### 8.1 Get the trust profile from Malcolm

1. In the web page, open the **Hedgehogs** tab.
2. Click **+ Add Hedgehog**.
3. In the box **Hedgehog installer**, click **Download malcolm-profile.json**.

**What you should see:** the file `malcolm-profile.json` in your downloads folder. It holds Malcolm's identity. It has no secrets.

Copy it to Hedgehog 1:

```bash
scp malcolm-profile.json sensor@hedgehog1.example.org:/tmp/malcolm-profile.json
```

**What you should see:** one line with `malcolm-profile.json` and `100%`.

### 8.2 Choose a route

There are two routes. Pick one.

- **Route A: paste a code.** Good for one Hedgehog at a time. No network settings needed.
- **Route B: join window.** Good for several Hedgehogs at once. Set **Networks allowed to ask to join** first (step 7).

For route B, open the window now: in **+ Add Hedgehog**, click **Open join window for 30 min**.

**What you should see (route B):** the button changes to **Close join window**.

### 8.3 Run the installer on the Hedgehog

Log in to the Hedgehog:

```bash
ssh sensor@hedgehog1.example.org
```

**What you should see:** a prompt on the Hedgehog.

Become root:

```bash
su -
```

**What you should see:** a prompt that ends with `#`.

```bash
cd /tmp
```

**What you should see:** no output.

```bash
sha256sum -c malcolm-updater-0.9.0-install.run.sha256
```

**What you should see:** `malcolm-updater-0.9.0-install.run: OK`.

Install and join:

```bash
bash malcolm-updater-0.9.0-install.run --join /tmp/malcolm-profile.json
```

**What you should see:**

- A **registration code** (a long block of text), with the line `Registration code (paste into Malcolm → Hedgehogs → + Add Hedgehog):`.
- An **8-digit verification number**.
- At the end: `Malcolm Updater 0.9.0 installed on <name> (hedgehog).`

To show the code and number again later, run as root on the Hedgehog:

```bash
malcolm-updater-sensor code
```

**What you should see:** the same code and number. After joining it says `This Hedgehog has joined Malcolm.`

### 8.4 Route A: paste the code

1. In the web page: **Hedgehogs** → **+ Add Hedgehog**.
2. Paste the code in **Registration code**.
3. Click **Check code**.
4. Compare the verification number with the number on the Hedgehog. They must be the same.
5. Check **Allow from**. This is the Hedgehog address as Malcolm sees it, for example `192.0.2.6`. Change it if the Hedgehog is behind NAT.
6. Click **Join Hedgehog**.

**What you should see:** the Hedgehog appears in the list. Within about a minute it fetches its certificate.

### 8.5 Route B: approve in the join window

1. On the **Hedgehogs** tab, a collapsed row appears above the list: *N new Hedgehogs want to join*. Open it.
2. Compare the verification number with the number on the Hedgehog.
3. Check the address under **Seen from**.
4. Click **Approve**, tick the box that the code matches, and click **Approve and allow address**.
5. Click **Reject** for a Hedgehog you do not know.
6. The window closes by itself. You can also close it with **Close window**.

**What you should see:** the message `<name> joined` and the Hedgehog in the list.

### 8.6 After joining

- The list may show *Joined · waiting for the Hedgehog to finish joining*. Wait one or two minutes.
- It may show *Joined · waiting for the Hedgehog stack*. Then start Hedgehog's own stack. Download and installation stay blocked until the stack runs.
- An approval of a join is valid for 24 hours.

Repeat step 8 for Hedgehog 2 (`hedgehog2.example.org`, `192.0.2.7`).

**What you should see:** both Hedgehogs in the list, with *ready for download* or a version number.

---

## 9. Update Malcolm and the Hedgehogs

### 9.1 Choose a release

1. Open the **Malcolm** tab.
2. Under **Choose release**, pick the **Source**:
   - **GitHub (online)**: Malcolm downloads from the internet.
   - **Local directory**: files you copied to `/home/malcolm/offline`. See [9.2](#92-prepare-an-update-without-internet) for the files and the folder.
3. Click **Refresh releases**.
4. Pick the **Target release**.

**What you should see:** the target version next to the current version at the top.

### 9.2 Prepare an update without internet

For a site without internet, collect the release files on another computer and copy them to Malcolm. Each release has its own folder, named after the version to install: `/home/malcolm/offline/<target version>/`.

#### Files in the folder

This example updates from 26.09.0 to 26.10.0.

```text
/home/malcolm/offline/26.10.0/
  malcolm-26.10.0-docker_install.zip
  release-26.10.0.json
  malcolm_..._images.tar.xz.01, .02, ...
  hedgehog_..._images.tar.xz.01, .02, ...
  malcolm-26.09.0-docker_install.zip
  release-26.09.0.json
```

| File | Purpose |
| --- | --- |
| `malcolm-<target>-docker_install.zip` | The new release. Without it, the version does not appear in the web UI. |
| `release-<target>.json` | The GitHub release data, with the size and SHA-256 of every file |
| `malcolm_..._images.tar.xz.NN` | Container images to update Malcolm; all parts are needed |
| `hedgehog_..._images.tar.xz.NN` | Container images to update Hedgehogs; all parts are needed |
| `malcolm-<current>-docker_install.zip` and `release-<current>.json` | The version that runs now, used to carry the existing configuration over to the new release |

- Keep the file names as published on GitHub, and do not join the parts.
- Use the amd64 files, without `.arm64` in the name. The `.sha` files are not needed.
- Add the two files of the current version for every version in use. A Hedgehog may run a different version than Malcolm.
- Versions in between are not needed.

#### Steps

1. On a Linux computer with internet, download the files. The script collects everything listed above and checks each SHA-256:

   ```bash
   git clone https://github.com/MidnightShadow66/malcolm-updater.git
   cd malcolm-updater/updater
   python3 scripts/offline-download.py ./26.10.0 --release 26.10.0 --baseline 26.09.0
   ```

   The options are explained under [The download script](#the-download-script).

2. Copy the folder to Malcolm as the user `malcolm`:

   ```bash
   ssh malcolm@malcolm.example.org mkdir -p /home/malcolm/offline
   scp -r ./26.10.0 malcolm@malcolm.example.org:/home/malcolm/offline/
   ```

   With a USB drive, copy the folder to the same place and make sure the user `malcolm` can read it.

3. In the web UI, open the **Malcolm** tab and set **Source** to **Local directory**. Keep the release directory at `/home/malcolm/offline`, without the version.

4. Click **Refresh releases**, choose the version and prepare it. From here the procedure is the same as with internet.

The Hedgehogs need no files by hand; they receive the release from Malcolm.

#### The download script

`offline-download.py` is the recommended way to fill the folder. It needs Python 3, `curl` and an internet connection, and no root access.

| Parameter | Meaning | Default |
| --- | --- | --- |
| `folder` | Folder to create; give it the name of the target version | Required |
| `--release` | Version to install, for example `26.10.0` | `latest` |
| `--baseline` | Version that runs now; repeat it when Malcolm and the Hedgehogs run different versions | None |
| `--profile` | Which images to download: `malcolm`, `hedgehog` or `both` | `both` |

Malcolm on 26.09.0 with some Hedgehogs still on 26.08.0:

```bash
python3 scripts/offline-download.py ./26.10.0 --release 26.10.0 --baseline 26.09.0 --baseline 26.08.0
```

Only Malcolm, without Hedgehog images:

```bash
python3 scripts/offline-download.py ./26.10.0 --release 26.10.0 --baseline 26.09.0 --profile malcolm
```

Always give `--baseline`: without it, the files of the current version are missing and the update cannot be prepared. If the download is interrupted, run the same command again. Files that are complete are checked and kept, and a partial file continues where it stopped.

#### Check in advance

- The release must include image archives on GitHub. When they are missing, an online Malcolm can fetch the images from the container registry, but an offline one cannot.
- The Debian packages `bubblewrap`, `python3-dotenv` and `python3-ruamel.yaml` must be installed on Malcolm and on each Hedgehog, and `tmux` on Malcolm. Without internet, install them from local package files first.
- The message `Official GitHub release JSON missing for <version>` means that `release-<version>.json` is not in the folder.

### 9.3 Update Malcolm

You have two ways.

**Way 1: one button.**

1. Click **Prepare & Install Malcolm**.
2. Confirm.
3. It prepares the release and checks the configuration. Only when the result is READY TO INSTALL does it install.

**Way 2: two buttons.**

1. Click **Prepare Malcolm Release**. Wait until it is ready.
2. Optional: click **View plan** and **View audit**.
3. Click **Install Malcolm Release** and confirm.

Notes:

- The target must be newer than the version that runs now.
- During the installation Malcolm restarts. The web page is away for a while. It comes back by itself. The job keeps running.
- After the installation Malcolm checks itself. To repeat checks, use **Verify Configuration**, **Verify Runtime** or **Verify Installation** under **Recovery**.
- Links you added to the **Navigation** panel of Malcolm's dashboards are gone after an upgrade. Malcolm resets that panel itself. Put your own links in a Markdown visualization of your own instead. See "Dashboards after a Malcolm upgrade" in `OPERATIONS.md`.

**What you should see:** a progress log, and at the end the new version as current version.

### 9.4 Prepare a Hedgehog release

1. On the **Malcolm** tab, pick the Hedgehog version as **Target release**.
2. Click **Prepare Hedgehog Release**.

**What you should see:** the job ends without error. The release can now be chosen on the **Hedgehogs** tab.

### 9.5 Update Hedgehogs

1. Open the **Hedgehogs** tab.
2. Pick the **Target release** at the top.
3. Each Hedgehog shows five phases: **Joined → Download → SHA-256 → Install → Done**.
4. In the column **Next step**, use one of these buttons:

| Button | What it does |
|---|---|
| **Download & install** | One decision for both steps. The Hedgehog downloads. After the SHA-256 check, Malcolm starts the installation by itself inside the Hedgehog's install window, if there is enough disk space. You confirm that a VM backup or snapshot exists. |
| **Approve download** | Only the download. You choose how many hours the approval is valid (default 168). |
| **Approve installation** | Appears after *SHA-256 confirmed*. Starts the installation in the install window. |
| **Retry installation** | Appears after a failed installation. Nothing is retried by itself. |
| **Revoke** | Stops an approval before the installation starts. |

For several Hedgehogs at once: tick their boxes. A bar appears at the bottom with the same buttons.

Notes:

- *Low disk* means the Hedgehog has too little free space. Free space first.
- *Paused · outside its download window* is normal. It continues when the window opens.
- *install held: <reason>* means it waits, for example for disk space. It continues by itself.

**What you should see:** the Hedgehog ends in **Done** with *Installed <version>*. If it shows *Failed*, see step 13.

---

## 10. Ports

| From | To | Protocol and port | Purpose |
|---|---|---|---|
| Your browser | Malcolm | TCP 443 (HTTPS) | The web page `https://<malcolm-address>/updater/`. |
| Hedgehog | Malcolm | TCP 8448 | Joining, downloads and status (mutual TLS). The updater opens it per Hedgehog. |
| Hedgehog | Malcolm | UDP 123 (NTP) | Time from Malcolm. Only when **Malcolm serves time to Hedgehogs** is on. Malcolm's firewall already allows it; the updater adds no rule. |
| Malcolm | Your time server (192.0.2.123) | UDP 123 (NTP) | Malcolm's own time. |
| Malcolm | Internet: `api.github.com`, `github.com`, `ghcr.io` | TCP 443 (HTTPS) | Only for the source **GitHub (online)**. Not needed with **Local directory**. |

- Malcolm never connects to a Hedgehog. The Hedgehog always starts the connection.
- The old port 8449 is no longer used.

**What you should see:** in **Settings → Firewall on TCP 8448**, one rule for each Hedgehog that joined.

---

## 11. Upgrade the updater itself

1. Make sure no job and no download is running.
2. Upgrade **Malcolm first**, then the Hedgehogs.
3. Copy the new files as in step 4. Check them as in step 3.

On Malcolm, as root (`su -`), in `/tmp`:

```bash
bash malcolm-updater-0.9.0-install.run
```

**What you should see:** `Malcolm Updater 0.9.0 installed on <name> (malcolm).` You are not asked for a password. Reload the web page and sign in again.

On each Hedgehog that already joined, as root (`su -`), in `/tmp`. Use no options:

```bash
bash malcolm-updater-0.9.0-install.run
```

**What you should see:** `Malcolm Updater 0.9.0 installed on <name> (hedgehog).`

Notes:

- Do not use `--join` again on a Hedgehog that already joined.
- A Hedgehog that is still joining can be upgraded the same way. It finishes joining after the upgrade.
- Your settings, certificates, approvals and releases stay.

---

## 12. Uninstall

This removes the updater from one machine. Malcolm and Hedgehog themselves stay. The time zone stays.

What is removed: the updater services and containers, the web page route, the updater firewall rules, its traffic shaping, its block in `ntp.conf` (the old file comes back), its files and state in `/opt/malcolm-updater` and `/var/lib/malcolm-updater`, and the downloaded releases.

Optional: to stop one Hedgehog from using Malcolm, open it in the web page and click **Remove Hedgehog**. This revokes its certificate and removes its firewall rule.

On each machine you want to clean, as root (`su -`):

```bash
bash /opt/malcolm-updater/uninstall.sh --yes
```

**What you should see:** a list of steps. Failed steps, if any, are listed at the end.

---

## 13. If something goes wrong

Run these as root (`su -`) on the machine with the problem.

### On Malcolm

Web page back end:

```bash
journalctl -u malcolm-updater-web.service -n 200
```

**What you should see:** the latest log lines of the web page back end.

Root helper (firewall, time, traffic shaping):

```bash
journalctl -u malcolm-updater-priv.service -n 200
```

**What you should see:** the latest log lines of the helper.

Time zone and NTP changes:

```bash
journalctl -u malcolm-updater-host.service -n 200
```

**What you should see:** the latest log lines of the time service.

Sender (downloads to the Hedgehogs):

```bash
docker logs --tail 200 malcolm-updater-1
```

**What you should see:** the latest log lines of the sender.

Job results and the decision log are files in `/var/lib/malcolm-updater/web/results` (the decision log is `decisions.jsonl`). You also see them in the **Activity** tab.

### On a Hedgehog

Hedgehog agent (joining, reports, installation):

```bash
journalctl -u malcolm-updater-sensor.service -n 200
```

**What you should see:** the latest log lines of the agent.

Download client:

```bash
docker logs --tail 200 malcolm-updater-1
```

**What you should see:** the latest log lines of the download client. `transfer_paused` is normal outside a download window.

Root helper (time):

```bash
journalctl -u malcolm-updater-priv.service -n 200
```

**What you should see:** the latest log lines of the helper.

Registration code and verification number:

```bash
malcolm-updater-sensor code
```

**What you should see:** the code, or `This Hedgehog has joined Malcolm.` The code is also stored in `/var/lib/malcolm-updater/client/registration.txt`.

### Common problems

- **Installer says "Run this installer as root (su -)."** Run `su -` first.
- **Installer says "This Hedgehog has not joined Malcolm yet."** Use `--join /tmp/malcolm-profile.json` (step 8).
- **Installer says "--join is for a Hedgehog".** You are on Malcolm. Run it without `--join`.
- **Installer says it found 0 or 2 Malcolm installations.** Add `--root DIR` with the right folder.
- **Hedgehog never appears in the join window.** Check that its network is in **Networks allowed to ask to join**, and that the window is open. Or use route A.
- **Forgot the `updater-admin` password.** See step 5.4.
