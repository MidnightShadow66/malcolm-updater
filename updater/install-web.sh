#!/bin/bash
# Install or refresh the browser management backend on Malcolm. Run as root (via su), on every Malcolm
# installation or upgrade (install-run.sh.in).
# The backend itself runs as the Malcolm installation user; see systemd/malcolm-updater-web.service.in.
set -eu
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
cd /opt/malcolm-updater
sha256sum --quiet -c SHA256SUMS
test "$(id -u)" = 0
root=/home/malcolm/Malcolm
grep -qx MALCOLM_PROFILE=malcolm "$root/config/process.env"
user=$(stat -c %U "$root")
group=$(stat -c %G "$root")
test "$user" != root
python3 -B scripts/cache_permissions.py
test -x /usr/bin/tmux || apt-get install -y --no-install-recommends tmux
state=/var/lib/malcolm-updater/web
install -d -m 0700 -o "$user" -g "$group" "$state" "$state/results"
# 0.6.x kept job results in a root-owned directory; move them to the user's state directory once.
if [[ -d /home/.malcolm-updater-state && ! -L /home/.malcolm-updater-state ]]; then
  find /home/.malcolm-updater-state -maxdepth 1 -type f -exec mv -n -t "$state/results" {} +
  rmdir /home/.malcolm-updater-state 2>/dev/null || true
fi
if [[ ! -e "$state/account.json" || "${1:-}" == --reset-password ]]; then
  python3 - <<'PY'
import getpass,hashlib,json,os,secrets,tempfile
p="/var/lib/malcolm-updater/web"
pw=getpass.getpass("Set password for updater-admin: ")
if len(pw)<12 or pw!=getpass.getpass("Repeat password: "): raise SystemExit("Invalid input (minimum 12 characters)")
salt=secrets.token_bytes(16)
with tempfile.NamedTemporaryFile(dir=p,mode="w",delete=False) as f:
    json.dump(dict(salt=salt.hex(),hash=hashlib.scrypt(pw.encode(),salt=salt,n=16384,r=8,p=1).hex()),f)
os.replace(f.name,p+"/account.json")
PY
fi
# Check the existing nginx configuration, then record the nginx worker group for the socket.
python3 -B scripts/proxy_install.py --check
python3 -B scripts/proxy_install.py --group
chown -R --no-dereference "$user:$group" "$state"
# Replace the 0.6.x root-run backend unit with the unprivileged one.
systemctl disable --now malcolm-updater-proxy.service 2>/dev/null || true
rm -f /etc/systemd/system/malcolm-updater-proxy.service /etc/systemd/system/malcolm-updater-web@.service
gid=$(cat "$state/proxy-gid")
sed -e "s/@USER@/$user/" -e "s/@GROUP@/$group/" -e "s/@PROXY_GID@/$gid/" \
  systemd/malcolm-updater-web.service.in > /etc/systemd/system/malcolm-updater-web.service
systemctl daemon-reload
systemctl enable malcolm-updater-web.service
systemctl restart malcolm-updater-web.service
python3 -B scripts/proxy_install.py
python3 -B scripts/proxy_install.py --self-test
systemctl is-active --quiet malcolm-updater-web.service
