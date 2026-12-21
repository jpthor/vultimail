#!/usr/bin/env bash
set -euo pipefail
if [[ $# -lt 1 || $# -gt 2 || $1 == --help ]]; then
  echo 'Usage: sudo ./install-ubuntu.sh BOT_LINUX_USER [verified-protonmail-bridge.deb]'
  exit 0
fi
[[ $EUID == 0 ]] || { echo 'Run with sudo.' >&2; exit 1; }
bot=$1
[[ $bot =~ ^[a-z_][a-z0-9_-]*$ ]] && id "$bot" >/dev/null && [[ $(id -u "$bot") != 0 ]] ||
  { echo 'Specify an existing non-root bot user.' >&2; exit 1; }
# shellcheck source=/dev/null
source /etc/os-release
if [[ $ID != ubuntu || ! -d /run/systemd/system ]] || dpkg --compare-versions "$VERSION_ID" lt 22.04; then
  echo 'Requires Ubuntu 22.04 or newer with systemd.' >&2
  exit 1
fi
packages=(python3-venv socat ca-certificates)
if [[ $# == 2 ]]; then
  deb=$(realpath "$2")
  [[ $(dpkg-deb -f "$deb" Package) == protonmail-bridge ]] ||
    { echo 'Expected official protonmail-bridge package.' >&2; exit 1; }
  packages+=("$deb" pass gnupg)
fi
cd -- "$(dirname -- "$0")"
umask 022
apt-get update
apt-get install -y --no-install-recommends "${packages[@]}"
base=/opt/vultimail
install -d -o root -g root -m 0755 "$base"
install -d -o root -g root -m 0700 /etc/vultimail
getent group vultimail-clients >/dev/null || groupadd --system vultimail-clients
python3 -m venv "$base/venv"
"$base/venv/bin/python" -Im pip --isolated install --only-binary=:all: --require-hashes -r requirements.txt
install -m 0644 vultimail.py configure.py deploy/check.py "$base/"
install -m 0755 deploy/vultimail-{mcp,configure} /usr/local/bin/
install -m 0644 deploy/vultimail.socket deploy/vultimail@.service /etc/systemd/system/
"$base/venv/bin/python" -I -B "$base/vultimail.py" </dev/null
systemctl daemon-reload
systemctl enable --now vultimail.socket
usermod -aG vultimail-clients "$bot"
echo "Restart the bot's login or service to pick up its new group."
echo 'Start Bridge under a separate trusted user, then run sudo /usr/local/bin/vultimail-configure.'
echo 'Set your MCP client command to /usr/local/bin/vultimail-mcp (no arguments).'
