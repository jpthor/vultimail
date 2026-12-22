#!/bin/bash
# Only called by explicit Funnel setup. Use the signed stable apt repository.
set -euo pipefail
source /etc/os-release
[[ $ID == debian || $ID == ubuntu ]]
[[ $VERSION_CODENAME =~ ^[a-z]+$ ]]
umask 022
apt-get update
apt-get install -y --no-install-recommends ca-certificates curl
key=$(mktemp)
trap 'rm -f "$key"' EXIT
repo="https://pkgs.tailscale.com/stable/$ID"
curl -fsS "$repo/$VERSION_CODENAME.noarmor.gpg" -o "$key"
echo "3e03dacf222698c60b8e2f990b809ca1b3e104de127767864284e6c228f1fb39  $key" | sha256sum -c -
install -m 0644 "$key" /usr/share/keyrings/vultimail-tailscale.gpg
echo "deb [signed-by=/usr/share/keyrings/vultimail-tailscale.gpg] $repo $VERSION_CODENAME main" >/etc/apt/sources.list.d/vultimail-tailscale.list
apt-get update
apt-get install -y --no-install-recommends tailscale
