#!/usr/bin/env bash
# Install only the invitation integration on the existing Linux agent host.
# Run from the verified release archive. No service or enrollment changes.
set -euo pipefail
umask 077
base=/opt/vultimail
cd -- "$(dirname -- "$0")/connector"
[[ $EUID == 0 && -x $base/lite-venv/bin/python && -x $base/venv/bin/python ]] || {
    echo 'Use root on an existing Linux VultiMail connector.' >&2
    exit 1
}
# The two integration points at e37663e, or a repeat of this release.
compatible() {
    local name=$1 old=$2
    [[ ! -L $base/$name ]] || return 1
    if [[ -f $base/$name ]]; then
        cmp -s "$name" "$base/$name" || [[ $(sha256sum "$base/$name" | cut -d ' ' -f1) == "$old" ]]
    else
        [[ $old == absent ]]
    fi
}
compatible providers.py bdc6c2b9b65f509a1b65200b1ba7840399614d778e3cc8c6d134df109f680a9a &&
compatible protonlite_service.py f5a3089232d9818da7bba36eb82562a0aac233f9e8cb7907f5b2e30d66afc044 &&
compatible dav_invitations.py absent || {
    echo 'Unexpected connector version or local changes. Review the existing installation before upgrading.' >&2
    exit 1
}
"$base/lite-venv/bin/python" -I -B -c '
from importlib.metadata import version
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import requests
if version("protonlite") != "0.4.0+jpthor.12.vulti2": raise SystemExit("Unexpected SDK version")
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
