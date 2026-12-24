#!/bin/bash
# Copy only public guides and examples into a fresh release staging tree.
set -euo pipefail
cd "$(dirname "$0")/.."
root=${1:?release directory}
[[ -d $root/libexec && -f $root/install && ! -e $root/native ]]
install -m644 native/RELEASE.md "$root/README.md"
install -m644 dav-blood/deploy/Caddyfile "$root/"
for file in CONNECTOR.md mcp.example.json native/{README,COVERAGE,AUDIT,UPGRADE,RECOVERY,IMPORT,CONTAINER}.md \
    proton/{AUTHENTICATED,ENROLLMENT,README}.md proton/aliases/README.md \
    proton/transport/{README,CALENDAR,DRIVE,FAMILY,OUTGOING}.md \
    dav-blood/README.md dav-blood/deploy/{Caddyfile,example.toml,vultimail-dav-blood.service} \
    proton/deploy/vultimail-auth.service; do
    mkdir -p "$root/$(dirname "$file")"
    install -m644 "$file" "$root/$file"
done
# Retain the original entry point for existing installation instructions.
sed 's|](AUTHENTICATED.md)|](proton/AUTHENTICATED.md)|' proton/ENROLLMENT.md > "$root/ENROLLMENT.md"
chmod 644 "$root/ENROLLMENT.md"
