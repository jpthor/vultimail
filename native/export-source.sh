#!/bin/bash
# Export only the tracked sources needed by the native release build.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p dist
out=dist/vultimail-native-source.tar.gz
tmp=$(mktemp -d dist/.source.XXXXXXXX)
trap 'rm -rf "$tmp"' EXIT
git archive --format=tar --prefix=vultimail-source/ HEAD -- \
    AGENTS.md install.sh install-ubuntu.sh native \
    'blood/*.blood' blood/build-linux.sh blood/verify-linux.sh dav-blood \
    proton/{aliases,authenticated,blood,crypto,deploy,transport,LICENSE,AUTHENTICATED.md,ENROLLMENT.md} \
    deploy/{vultimail-mcp,PROTONLITE-NOTICES.md} \
    tests/{verify_worker.sh,worker_verify.blood,check_aliases.sh,check_native_mcp.sh,check_enrollment.sh} > "$tmp/tree.tar"
tar tf "$tmp/tree.tar" > "$tmp/files"
if grep -E '\.(py[cw]?|whl|pyz)$|/(venv|__pycache__)/' "$tmp/files"; then exit 1; fi
gzip -n < "$tmp/tree.tar" > "$tmp/source.gz"
mv "$tmp/source.gz" "$out"
