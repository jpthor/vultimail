#!/usr/bin/env bash
set -euo pipefail
args=()
dav_only=no
worker=blood
calendar_refresh=no
owner=
while (( $# )); do
  arg=$1
  shift
  case "$arg" in
    --dav-only) dav_only=yes ;;
    --python-worker) worker=python ;;
    --calendar-refresh) calendar_refresh=yes ;;
    --owner)
      [[ -z $owner && -n ${1:-} ]] || { echo 'Specify --owner OWNER_LINUX_USER once.' >&2; exit 1; }
      owner=$1
      shift ;;
    --help) args+=("$arg") ;;
    -*) echo "Unsupported installer option: $arg" >&2; exit 1 ;;
    *) args+=("$arg") ;;
  esac
done
set -- "${args[@]}"
if [[ $# -gt 1 || ${1:-} == --help ]]; then
  echo 'Usage: sudo ./install.sh [BOT_LINUX_USER] [--owner OWNER_LINUX_USER] [--python-worker]'
  echo 'Blood is the default. Select --python-worker to restore the Python MCP worker.'
  echo 'Existing connector: sudo ./install.sh BOT_LINUX_USER --dav-only'
  echo 'Current ProtonLite owner and DAV commands: sudo ./install.sh BOT_LINUX_USER --calendar-refresh'
  echo 'Use --owner to delegate native setup and reset to a separate trusted login account.'
  [[ $# -le 1 ]] || exit 1
  exit 0
fi
[[ $EUID == 0 ]] || { echo 'Run with sudo.' >&2; exit 1; }
root=$(cd -- "$(dirname -- "$0")" && pwd)
# shellcheck source=deploy/preflight.sh
source "$root/deploy/preflight.sh"
if [[ $# == 0 ]]; then
  [[ -t 0 ]] || { echo 'Specify the separate BOT_LINUX_USER for unattended installation.' >&2; exit 1; }
  read -r -p 'Existing unprivileged bot Linux username: ' bot
else
  bot=$1
fi
install_dav_tools() {
  install -m 0644 vultimail_dav.py vultimail_import.py requirements-dav.txt deploy/{dav_setup.py,install-tailscale.sh,vultimail-dav-managed.service} "$base/"
  install -m 0755 deploy/vultimail-{dav,setup} /usr/local/bin/
  id -u "$bot" > "$base/dav-bot"
  if [[ $calendar_refresh == yes ]]; then
    echo 'Existing owner only: vultimail-setup --refresh-calendars'
    return
  fi
  echo 'After Contacts enrollment: sudo vultimail-setup --dav --funnel (public) or --dav --private --url https://YOUR_HOST'
}
if [[ $dav_only == yes || $calendar_refresh == yes ]]; then
  [[ $worker == blood ]] || { echo 'Use --python-worker only with a full install.' >&2; exit 1; }
  base=/opt/vultimail
  [[ -z $owner && -x /usr/local/bin/vultimail-mcp && -f $base/owner.py ]] &&
    vultimail_bot_user_ok "$bot" && [[ " $(id -Gn "$bot") " == *" vultimail-clients "* ]] ||
    { echo 'Specify an existing VultiMail bot without --owner.' >&2; exit 1; }
  cd -- "$root"
  if [[ $calendar_refresh == yes ]]; then
    [[ $dav_only == no && -f $base/dav-bot && $(cat "$base/dav-bot") == "$(id -u "$bot")" &&
       -x $base/lite-venv/bin/python && -f $base/protonlite_service.py ]] ||
      { echo 'Specify the installed bot and --calendar-refresh only.' >&2; exit 1; }
    "$base/lite-venv/bin/python" -I -B -c 'import protonlite, sys; sys.exit(protonlite.__version__ not in ("0.4.0+jpthor.12", "0.4.0+jpthor.12.vulti1", "0.4.0+jpthor.12.vulti2", "0.4.0+jpthor.12.vulti3", "0.4.0+jpthor.12.vulti4"))'
    install -m 0644 deploy/{owner,protonlite_service,calendar_invites,dav_invitations}.py "$base/"
  fi
  install_dav_tools
  exit 0
fi
vultimail_check_roles "$bot" "$owner" || exit 1
base=/opt/vultimail
rules=/etc/sudoers.d/vultimail-owner
marker=$base/delegated-owner
if [[ -f $marker ]]; then
  previous=$(cat "$marker")
  [[ $previous != "$(id -u "$bot")" ]] || { echo 'The delegated owner cannot be a bot.' >&2; exit 1; }
fi
if [[ -n $owner ]]; then
  uid=$(id -u "$owner")
  [[ ${previous:-$uid} == "$uid" && ( ! -e $rules || -f $marker ) ]] ||
    { echo 'Review the existing VultiMail delegation before changing owners.' >&2; exit 1; }
  for dir in /var/lib/vultimail-{protonlite,simplelogin}; do
    [[ ! -L $dir && ( ! -e $dir || ( -d $dir && $(stat -c %u "$dir") == "$uid" ) ) ]] ||
      { echo "Unexpected adapter directory or owner at $dir. Check it before upgrading." >&2; exit 1; }
  done
fi
if ! vultimail_supported_os; then
  echo 'Requires Ubuntu 22.04+ or Debian 12+.' >&2
  exit 1
fi
mode=$(vultimail_init_mode)
packages=(python3-venv socat ca-certificates tmux sudo gnupg pinentry-curses)
cd -- "$root"
umask 022
if [[ $worker == blood ]]; then
  # Never run a compiler or worker as root. Reject missing or stale assets
  # before package changes, then verify the private staged copy again.
  blood/verify-linux.sh
  case $(uname -m) in
    x86_64) arch=x86_64 ;;
    aarch64) arch=arm64 ;;
  esac
fi
apt-get update
apt-get install -y --no-install-recommends "${packages[@]}"
install -d -o root -g root -m 0755 "$base"
if [[ $worker == blood ]]; then
  stage=$(mktemp -d "$base/.worker.XXXXXXXX")
  trap 'rm -rf -- "$stage"' EXIT
  install -o root -g root -m 0755 "dist/vultimail-blood-linux-$arch" "$stage/worker"
  blood/verify-linux.sh "$stage/worker"
fi
install -d -o root -g root -m 0700 /etc/vultimail
python3 -m venv "$base/lite-venv"
"$base/lite-venv/bin/python" -Im pip --isolated install --only-binary=:all: --require-hashes -r requirements-protonlite.txt
"$base/lite-venv/bin/python" -I -c 'import protonlite; assert protonlite.__version__ == "0.4.0+jpthor.12.vulti4"'
# SimpleLogin runs under the owner's HTTP environment. Copy only its standalone
# client from the verified SDK, keeping Proton session code out of the MCP venv.
sdk=$("$base/lite-venv/bin/python" -I -c 'from pathlib import Path; import protonlite_provider as p; print(Path(p.__file__).parent)')

install -m 0644 deploy/protonlite_service.py deploy/dav_invitations.py deploy/calendar_invites.py deploy/verification.py deploy/enrollment.py deploy/vulti_source.py deploy/PROTONLITE-NOTICES.md deploy/owner.py "$base/"
install -m 0755 deploy/vultimail-{setup,adapters} /usr/local/bin/
install -d /etc/systemd/user
install -m 0644 deploy/vultimail-{simplelogin,protonlite}.service /etc/systemd/user/
getent group vultimail-clients >/dev/null || groupadd --system vultimail-clients
python3 -m venv "$base/venv"
"$base/venv/bin/python" -Im pip --isolated install --only-binary=:all: --require-hashes -r requirements.txt
alias_pkg=$("$base/venv/bin/python" -I -c 'import sysconfig; print(sysconfig.get_path("purelib"))')/protonlite_provider
install -d -m 0755 "$alias_pkg"
install -m 0644 "$sdk"/{__init__,simplelogin}.py "$alias_pkg/"
"$base/venv/bin/python" -I -c 'from protonlite_provider.simplelogin import API'
install -m 0644 vultimail_cleanup.py vultimail_backup.py vultimail.py lite.py providers.py native.py suite.py simplelogin.py deploy/check.py "$base/"
install -m 0755 deploy/vultimail-{mcp,ctl,login,status,connect,arm} /usr/local/bin/
"$base/venv/bin/python" -I -B -c 'import sys; sys.path.insert(0, "/opt/vultimail"); import vultimail'
"$base/venv/bin/python" -I -B deploy/cutover.py
if [[ $worker == blood ]]; then
  mv -fT "$stage/worker" "$base/vultimail-blood"
  rmdir "$stage"
  trap - EXIT
  rm -f "$base/use-python-worker"
else
  install -o root -g root -m 0644 /dev/null "$base/use-python-worker"
fi
if [[ $mode == systemd ]]; then
  if [[ -x /usr/local/bin/vultimail-ctl ]]; then
    /usr/local/bin/vultimail-ctl stop >/dev/null 2>&1 || true
  fi
  install -m 0644 deploy/vultimail.socket deploy/vultimail@.service /etc/systemd/system/
  if [[ $worker == python ]]; then
    sed -i 's|^ExecStart=.*|ExecStart=/opt/vultimail/venv/bin/python -I -B /opt/vultimail/vultimail.py|' /etc/systemd/system/vultimail@.service
  fi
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
if [[ -n $owner ]]; then
  # Name with a dot keeps the candidate out of sudoers includedir processing.
  candidate=$(mktemp /etc/sudoers.d/.vultimail-owner.XXXXXXXX)
  trap 'rm -f "$candidate"' EXIT
  vultimail_owner_rules "$uid" > "$candidate"
  chmod 0440 "$candidate"
  visudo -cf "$candidate"
  install -d -m 0711 -o "$uid" /var/lib/vultimail-{protonlite,simplelogin}
  printf '%s\n' "$uid" > "$marker"
  chmod 0644 "$marker"
  mv -f "$candidate" "$rules"
  trap - EXIT
  echo "Native setup delegated to $owner. For agent setup, $owner runs vultimail-setup --arm-agent after preparing the profile and credential helper."
  echo "For headless setup, see ENROLLMENT.md for the explicit administrator approval command."
  echo "Once armed, $bot runs vultimail-connect with no arguments or sudo."
fi
usermod -aG vultimail-clients "$bot"
install_dav_tools
echo "Installed $worker MCP worker ($mode)."
echo "Restart the bot's login or service to pick up its new group."
echo 'Agents use only local MCP. Never open a Proton login page or request credentials.'
echo 'For manual setup, run vultimail-login privately as the owner without sudo. Reconnect MCP after setup.'
echo 'Use /usr/local/bin/vultimail-mcp with no arguments.'
if [[ $mode == standalone ]]; then
  echo 'After reboot, start the listener with sudo vultimail-ctl start.'
fi
