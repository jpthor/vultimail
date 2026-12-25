#!/bin/bash
# Check an extracted public bundle without starting the shipped programs.
set -euo pipefail
export LC_ALL=C
cd "${1:?extracted release root}"
root=$(pwd -P)
fail() { echo "Release check failed for $1" >&2; exit 1; }
for path in install stage.sh offline.sh vultimail-mcp libexec/vultimail-{blood,auth,dav-blood,aliases,tools,container}; do
    [[ -x $path && -f $path ]] || fail "$path"
done
for path in README.md ENROLLMENT.md CONNECTOR.md mcp.example.json Caddyfile \
    native/{README,COVERAGE,AUDIT,UPGRADE,RECOVERY,IMPORT,CONTAINER}.md proton/{AUTHENTICATED,ENROLLMENT}.md \
    proton/transport/{README,CALENDAR,DRIVE,FAMILY,OUTGOING}.md proton/aliases/README.md \
    dav-blood/README.md dav-blood/deploy/example.toml \
    systemd/user/vultimail-{auth.service,auth@.service,dav-blood.service,aliases.socket,aliases@.service} \
    systemd/system/vultimail{.socket,@.service}; do
    [[ -s $path ]] || fail "$path"
done
[[ -z $(find . ! -type f ! -type d -print -quit) ]] || fail "unexpected file type"
[[ -z $(find . -type f \( -iname '*.c' -o -iname '*.h' -o -iname '*.go' -o -iname '*.blood' \) -print -quit) ]] || fail "source code in binary bundle"
# Include every regular file exactly once. The manifest cannot include itself.
find . -type f ! -path ./SHA256SUMS -print | sed 's|^./||' | sort | \
    diff -u - <(cut -c67- SHA256SUMS | sort)
sha256sum --check --quiet SHA256SUMS
while IFS= read -r guide; do
    while IFS= read -r ref; do
        case "$ref" in https://*|\#*) continue ;; esac
        path="$(dirname "$guide")/${ref%%#*}"
        [[ -f $path && $(realpath "$path") == "$root/"* ]] || fail "$guide -> $ref"
    done < <(grep -Eo '\]\([^)]+\)' "$guide" | sed 's/^..//;s/.$//')
done < <(find . -type f -name '*.md' ! -path './licenses/*')
