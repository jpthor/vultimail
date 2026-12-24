#!/bin/bash
# Run only in a disposable Linux VM. No installed VultiMail instance is used.
set -euo pipefail
[[ $# == 1 && -x $1 && $EUID == 0 && $(cat /proc/1/comm) == systemd ]] || {
  echo "Usage on a disposable systemd host as root: $0 /path/to/vultimail-blood" >&2
  exit 2
}
root=$(cd -- "$(dirname -- "$0")/.." && pwd)
grep -Fxq 'ExecStart=/opt/vultimail/vultimail-blood' "$root/deploy/vultimail@.service" ||
  { echo "The systemd unit does not select the native worker." >&2; exit 1; }
# /run can be mounted noexec. Use a new directory on the target executable FS.
work=$(mktemp -d /opt/vmbloodXXXXXX)
unit=${work##*/}
prefix=/run/systemd/system/$unit
cleanup() {
  systemctl stop "$unit.socket" "$unit@*.service" >/dev/null 2>&1 || true
  systemctl reset-failed "$unit@*.service" >/dev/null 2>&1 || true
  rm -f "$prefix.socket" "$prefix@.service"
  systemctl daemon-reload
  rm -rf -- "$work"
}
trap cleanup EXIT
chmod 0711 "$work"
install -m 0755 "$1" "$work/worker"
sed -e "s|^ListenStream=.*|ListenStream=$work/listener|" -e 's/^SocketGroup=.*/SocketGroup=root/' \
    "$root/deploy/vultimail.socket" > "$prefix.socket"
# Keep the original service's security and credential-loading directives. The
# namespace hides the entire host /var/lib behind our own disposable fixture.
sed -e "s|^ExecStart=.*|ExecStart=$work/worker|" \
    -e "s|^LoadCredential=config.json:.*|LoadCredential=config.json:$work/config.json|" \
    "$root/deploy/vultimail@.service" > "$prefix@.service"
printf '\n[Service]\nBindReadOnlyPaths=%s/lib:/var/lib\n' "$work" >> "$prefix@.service"
install -d -m 0711 "$work/lib"
install -d -m 0711 -o 65534 "$work/lib/vultimail-protonlite" "$work/lib/vultimail-simplelogin"
systemctl daemon-reload
systemctl start "$unit.socket"
if ! python3 -I -B "$root/tests/blood_systemd_fixture.py" "$work"; then
  journalctl --no-pager -n 40 -u "$unit.socket" -u "$unit@*.service" || true
  exit 1
fi
