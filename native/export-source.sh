#!/bin/bash
# Export only the tracked sources needed by the native release build.
set -euo pipefail
cd "$(dirname "$0")/.."
git ls-tree -r -z --name-only HEAD | native/check-sources.sh
mkdir -p dist
out=dist/vultimail-native-source.tar.gz
tmp=$(mktemp -d dist/.source.XXXXXXXX)
trap 'rm -rf "$tmp"' EXIT
git archive --format=tar --prefix=vultimail-source/ HEAD -- \
    AGENTS.md README.md CONNECTOR.md WORKFLOWS.md BACKUP.md PROTONLITE.md SYNC.md DAV.md HEADLESS.md IMPORT.md ENROLLMENT.md \
    mcp.example.json check-mail.sh install.sh install-ubuntu.sh native \
    'blood/*.blood' blood/AGENTS.md blood/README.md blood/build-linux.sh blood/verify-linux.sh dav-blood \
    proton/{aliases,authenticated,blood,crypto,vmdb,vmhttp,deploy,transport,LICENSE,README.md,AUTHENTICATED.md,ENROLLMENT.md,native.sh,owner-entry.txt} \
    deploy/PROTONLITE-NOTICES.md \
    tests/native_container_linux.sh tests/native_container.Dockerfile \
    tests/{verify_worker.sh,worker_verify.blood,check_aliases.sh,check_native_mcp.sh,check_enrollment.sh,owner_tty.c,check_auth.sh,build_native.sh,native_install_linux.sh,native_migration_linux.sh,native_upgrade_linux.sh,native_access_linux.sh} > "$tmp/tree.tar"
tar tf "$tmp/tree.tar" > "$tmp/files"
if grep -E '\.(py[cw]?|whl|pyz)$|/(venv|__pycache__)/' "$tmp/files"; then exit 1; fi
gzip -n < "$tmp/tree.tar" > "$tmp/source.gz"
# Keep the sidecar in sync when reusing a checkout for successive ports.
name=${out##*/}
mv "$tmp/source.gz" "$tmp/$name"
(
    cd "$tmp"
    if command -v sha256sum >/dev/null; then
        sha256sum "$name"
    else
        shasum -a 256 "$name"
    fi
) > "$tmp/$name.sha256"
mv "$tmp/$name" "$out"
mv "$tmp/$name.sha256" "$out.sha256"
