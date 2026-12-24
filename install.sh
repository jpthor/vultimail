#!/bin/bash
# Source-tree launcher. The archive also works by itself from a trusted directory.
set -euo pipefail
cd "$(dirname "$0")"
case ${1:-} in
    --help|-h|'')
        echo 'Build as a regular user with ./install.sh --build'
        echo 'Fresh Linux host: sudo ./install.sh BOT_LINUX_USER --owner OWNER_LINUX_USER'
        echo 'Legacy systemd connector: append --migrate to stage alongside the existing service.'
        echo 'Existing standalone connector under tini: append --migrate-container. See native/CONTAINER.md.'
        exit 0 ;;
    --build)
        [[ $# == 1 && $EUID != 0 ]] || { echo 'Build as a regular user.' >&2; exit 2; }
        exec native/package-linux.sh ;;
esac
[[ $EUID == 0 ]] || { echo 'Run the installer with sudo.' >&2; exit 1; }
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
[[ ( $# == 3 || ( $# == 4 && ( $4 == --migrate || $4 == --migrate-container ) ) ) && $2 == --owner && $1 != -* ]] || { echo 'See ./install.sh --help' >&2; exit 2; }
case "$(uname -sm)" in
    'Linux aarch64') arch=arm64 ;;
    'Linux x86_64') arch=x86_64 ;;
    *) echo 'Requires Linux ARM64 or x86-64.' >&2; exit 2 ;;
esac
archive="dist/vultimail-native-linux-$arch.tar.gz"
[[ -f $archive && -f $archive.sha256 ]] || { echo 'Run ./install.sh --build first.' >&2; exit 1; }
umask 077
temp=$(mktemp -d /var/tmp/vultimail.XXXXXXXX)
trap 'rm -rf -- "$temp"' EXIT
cp -- "$archive" "$temp/release"
read -r pin _ < "$archive.sha256"
[[ $pin =~ ^[0-9a-f]{64}$ ]]
echo "$pin  $temp/release" | sha256sum --check --quiet
tar -xzf "$temp/release" --no-same-owner -C "$temp"
cd "$temp/vultimail-native"
umask 022
./install "$@"
