#!/usr/bin/env bash
set -euo pipefail
full=no
protonlite=no
args=()
for arg in "$@"; do
  case "$arg" in
    --full) full=yes ;;
    --protonlite) protonlite=yes ;;
    *) args+=("$arg") ;;
  esac
done
set -- "${args[@]}"
if [[ $# -lt 1 || $# -gt 2 || $1 == --help ]]; then
  echo 'Usage: sudo ./install.sh BOT_LINUX_USER [--full] [--protonlite] [verified-protonmail-bridge.deb]'
  exit 0
fi
[[ $EUID == 0 ]] || { echo 'Run with sudo.' >&2; exit 1; }
root=$(cd -- "$(dirname -- "$0")" && pwd)
# shellcheck source=deploy/preflight.sh
source "$root/deploy/preflight.sh"
bot=$1
vultimail_bot_user_ok "$bot" ||
  { echo 'Specify an existing non-root bot user.' >&2; exit 1; }
if ! vultimail_supported_os; then
  echo 'Requires Ubuntu 22.04+ or Debian 12+.' >&2
  exit 1
fi
mode=$(vultimail_init_mode)
packages=(python3-venv socat ca-certificates)
if [[ $# == 2 ]]; then
  deb=$(realpath "$2")
  [[ $(dpkg-deb -f "$deb" Package) == protonmail-bridge ]] ||
    { echo 'Expected official protonmail-bridge package.' >&2; exit 1; }
  packages+=("$deb" pass gnupg)
fi
if [[ $full == yes ]]; then
  if [[ $# == 1 ]] && ! command -v protonmail-bridge >/dev/null; then
    echo 'Install Bridge first or include its verified .deb after --full.' >&2
    exit 1
  fi
  packages+=(curl unzip apache2-utils tmux sudo util-linux)
fi
if [[ $protonlite == yes ]]; then
  packages+=(tmux sudo)
fi
cd -- "$root"
umask 022
apt-get update
apt-get install -y --no-install-recommends "${packages[@]}"
base=/opt/vultimail
install -d -o root -g root -m 0755 "$base"
install -d -o root -g root -m 0700 /etc/vultimail
if [[ $full == yes ]]; then
  bash deploy/install-adapters.sh
fi
if [[ $protonlite == yes ]]; then
  python3 -m venv "$base/lite-venv"
  "$base/lite-venv/bin/python" -Im pip --isolated install --only-binary=:all: --require-hashes -r requirements-protonlite.txt
  "$base/lite-venv/bin/python" -I -c 'import protonlite; assert protonlite.__version__ == "0.4.0"'
  install -m 0644 deploy/protonlite_service.py deploy/PROTONLITE-NOTICES.md "$base/"
fi
if [[ $full == yes || $protonlite == yes ]]; then
  install -m 0644 deploy/owner.py "$base/"
  install -m 0755 deploy/vultimail-{setup,adapters} /usr/local/bin/
  install -d /etc/systemd/user
  install -m 0644 deploy/vultimail-simplelogin.service /etc/systemd/user/
  if [[ $full == yes ]]; then
    install -m 0644 deploy/vultimail-{carbonate,drive}.service /etc/systemd/user/
  fi
  if [[ $protonlite == yes ]]; then
    install -m 0644 deploy/vultimail-protonlite.service /etc/systemd/user/
  fi
fi
getent group vultimail-clients >/dev/null || groupadd --system vultimail-clients
python3 -m venv "$base/venv"
"$base/venv/bin/python" -Im pip --isolated install --only-binary=:all: --require-hashes -r requirements.txt
install -m 0644 vultimail.py lite.py suite.py simplelogin.py management.py configure.py deploy/check.py "$base/"
install -m 0755 deploy/vultimail-{mcp,configure,ctl,login,status} /usr/local/bin/
"$base/venv/bin/python" -I -B "$base/vultimail.py" </dev/null
if [[ $mode == systemd ]]; then
  if [[ -x /usr/local/bin/vultimail-ctl ]]; then
    /usr/local/bin/vultimail-ctl stop >/dev/null 2>&1 || true
  fi
  install -m 0644 deploy/vultimail.socket deploy/vultimail@.service /etc/systemd/system/
  systemctl daemon-reload
  systemctl enable --now vultimail.socket
else
  if getent passwd vultimail >/dev/null; then
    :
  else
    useradd --system --user-group --home-dir /nonexistent --shell /usr/sbin/nologin \
      --comment 'VultiMail worker' vultimail
  fi
  install -m 0755 deploy/vultimail-supervisor.py "$base/vultimail-supervisor.py"
  install -d -o root -g root -m 0755 /run/vultimail
  touch /var/log/vultimail.log
  chown root:root /var/log/vultimail.log
  chmod 0600 /var/log/vultimail.log
  if [[ -d /run/systemd/system ]]; then
    systemctl disable --now vultimail.socket >/dev/null 2>&1 || true
  fi
  rm -f /etc/systemd/system/vultimail.socket /etc/systemd/system/vultimail@.service
  /usr/local/bin/vultimail-ctl restart
fi
usermod -aG vultimail-clients "$bot"
echo "Restart the bot's login or service to pick up its new group."
echo 'Agents use only local MCP. Never open a Proton login page or request credentials.'
if [[ $full == no && $protonlite == no ]]; then
  echo 'For initial setup the owner runs /usr/local/bin/vultimail-login in a separate trusted user terminal.'
  echo 'Keep Bridge running. The owner then runs sudo /usr/local/bin/vultimail-configure in another terminal.'
fi
echo 'Set your MCP client command to /usr/local/bin/vultimail-mcp (no arguments).'
if [[ $mode == standalone ]]; then
  echo 'No systemd is running. Manage the socket listener with sudo vultimail-ctl start|stop|status.'
  echo 'After a reboot, start the listener again with sudo vultimail-ctl start.'
fi
if [[ $full == yes ]]; then
  echo 'Run vultimail-setup privately as the trusted owner without sudo to connect all five services.'
fi

if [[ $protonlite == yes ]]; then
  echo 'Optional pilot installed. The trusted owner selects it with vultimail-setup --protonlite in a private terminal.'
fi
