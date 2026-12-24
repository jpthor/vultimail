#!/usr/bin/env bash
# Install only the invitation integration on the existing Linux agent host.
# Run from a verified staging directory. No service or enrollment changes.
set -euo pipefail
umask 077
base=/opt/vultimail
cd -- "$(dirname -- "$0")/connector"
[[ $EUID == 0 && -x $base/lite-venv/bin/python && -x $base/venv/bin/python ]] || {
    echo 'Use root on an existing Linux VultiMail connector.' >&2
    exit 1
}
# Support the pre-invitation baseline, VultiDAV 0.2.0, 025cf9a, or a repeat install.
compatible() {
    local name=$1 old=$2 digest expected
    [[ ! -L $base/$name ]] || return 1
    if [[ -f $base/$name ]]; then
        cmp -s "$name" "$base/$name" && return 0
        digest=$(sha256sum "$base/$name" | cut -d ' ' -f1) || return 1
        shift
        for expected in "$@"; do
            [[ $digest == "$expected" ]] && return 0
        done
        return 1
    else
        [[ $old == absent ]]
    fi
}
compatible providers.py bdc6c2b9b65f509a1b65200b1ba7840399614d778e3cc8c6d134df109f680a9a 55a3b75c24d66fa92202a69d0937a05c033286e8701472a676c03702b0a660ca 9344ec2b4eb175d2cd4cafe1dbd4b801e8f150979267525ce1a1183bf2c23740 b05f199dafc79a76d30e662bcdd3ba7603097d24cc7dcec9d884e5026ddea105 32857f42a869ce22a67e5b72d075571f8e5fcd3716b882c8a9789d8bd08e56fb &&
compatible protonlite_service.py f5a3089232d9818da7bba36eb82562a0aac233f9e8cb7907f5b2e30d66afc044 2d95a7900007d3e67a9f335700aa318111a1aefe3fb71933a99a67736950b598 bbb95208aa101fb0628bfffd46660c6ea3992ca45ced75a6daabcc23b328291a &&
compatible dav_invitations.py absent 976191a8dab384a3e9a0ede6eb3b631ab249c0a575950962746f451936d2498f c0cc0e90a13d0662f388efc619fdbd080cb6e63be5a9c8e9e7d64321054cb7f3 e1364e8380fda9ea10b15bcedd0deb389496c033818256908e59e740ee32ba79 || {
    echo 'Unexpected connector version or local changes. Review the existing installation before upgrading.' >&2
    exit 1
}
"$base/lite-venv/bin/python" -I -B -c '
from importlib.metadata import version
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import requests
if version("protonlite") not in ("0.4.0+jpthor.12.vulti2", "0.4.0+jpthor.12.vulti3", "0.4.0+jpthor.12.vulti4"): raise SystemExit("Unexpected SDK version")
'
work=$(mktemp -d "$base/.dav-upgrade.XXXXXXXX")
mkdir "$work/previous"
files=(dav_invitations.py protonlite_service.py providers.py)
for file in "${files[@]}"; do
    if [[ -f "$base/$file" ]]; then cp -p "$base/$file" "$work/previous/"; fi
    install -o root -g root -m 0644 "$file" "$work/$file"
done
echo "Previous code saved in $work/previous"
for file in "${files[@]}"; do mv -fT "$work/$file" "$base/$file"; done
echo 'Owner must restart the private adapter. Reconnect the MCP worker afterwards.'
