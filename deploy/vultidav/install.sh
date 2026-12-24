#!/usr/bin/env bash
# Run on an x86-64 Debian/Ubuntu systemd host. No network access required.
set -euo pipefail
if [[ $# != 3 || ! $3 =~ ^[a-f0-9]{64}$ ]]; then
    echo "Usage: sudo ./install.sh BINARY CONFIG.toml EXPECTED_SHA256" >&2
    exit 2
fi
[[ $EUID == 0 && $(uname -sm) == "Linux x86_64" && -d /run/systemd/system ]] || {
    echo "Use root on an x86-64 Linux host with systemd." >&2
    exit 1
}
here=$(cd "$(dirname "$0")" && pwd)
umask 077
tmp=$(mktemp -d /usr/local/bin/.vultidav.XXXXXXXX)
trap 'rm -rf "$tmp"' EXIT
install -m 0755 -- "$1" "$tmp/server"
printf '%s  %s\n' "$3" "$tmp/server" | sha256sum -c -
if ! id vultimail >/dev/null 2>&1; then
    useradd --system --user-group --home-dir /var/lib/vultidav --no-create-home \
      --shell /usr/sbin/nologin vultimail
fi
[[ $(id -u vultimail) != 0 && $(id -gn vultimail) == vultimail &&
    $(getent passwd vultimail | cut -d: -f6,7) == /var/lib/vultidav:/usr/sbin/nologin ]] || {
    echo "The vultimail account is already in use. Deploy VultiDAV on a separate VPS." >&2
    exit 1
}
install -d -m 0700 -o vultimail -g vultimail /var/lib/vultidav
install -d -m 0750 -g vultimail /etc/vultidav
install -m 0640 -g vultimail -- "$2" "$tmp/config.toml"
chgrp vultimail "$tmp"
chmod 0750 "$tmp"
runuser -u vultimail -- env -i HOME=/var/lib/vultidav PATH=/usr/bin:/bin \
  "$tmp/server" --config "$tmp/config.toml" check
# Only publish a verified executable and a validated configuration.
install -m 0640 -g vultimail "$tmp/config.toml" /etc/vultidav/config.toml.new
mv -fT /etc/vultidav/config.toml.new /etc/vultidav/config.toml
mv -fT "$tmp/server" /usr/local/bin/vultidav
install -m 0644 "$here/vultidav.service" /etc/systemd/system/vultidav.service
systemctl daemon-reload
systemctl enable vultidav.service
systemctl restart vultidav.service
systemctl is-active vultidav.service
