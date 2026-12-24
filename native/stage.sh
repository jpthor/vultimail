#!/bin/bash
# Materialize the service tree under a NEW staging root. No account enrollment,
# privileged commands, systemd calls, network activity or in-place upgrades.
set -euo pipefail
cd "$(dirname "$0")"
if [[ $# != 2 || $1 != /* || ! $2 =~ ^[a-z_][a-z_0-9-]*$ || $2 == root || $2 == vultimail-worker || $2 == vultimail-native-worker ]]; then
    echo 'Usage: stage.sh /absolute/new-root owner-login' >&2
    exit 2
fi
dest=$1
owner=$2
sha256sum --check --quiet SHA256SUMS
mkdir -m755 -- "$dest"
home="$dest/home/$owner"
install -d -m755 "$dest"/{usr/local/bin,etc/systemd/system,opt/vultimail-native/libexec}
install -d -m700 "$home" "$home/.local/libexec" "$home/.config/systemd/user"
install -m755 libexec/vultimail-{blood,tools,container} "$dest/opt/vultimail-native/libexec/"
install -m755 libexec/vultimail-{aliases,auth,dav-blood} "$home/.local/libexec/"
install -m755 vultimail-mcp "$dest/usr/local/bin/"
install -m644 systemd/system/* "$dest/etc/systemd/system/"
install -m644 systemd/user/* "$home/.config/systemd/user/"
echo "Staged native binaries and unit templates in $dest. No configuration, accounts or services were changed."
