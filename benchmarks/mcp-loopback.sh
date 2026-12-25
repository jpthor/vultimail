#!/bin/bash
# Run only on an isolated copy. The test owner must never reach a real host.
set -euo pipefail
cd "$(dirname "$0")/.."
export VULTIMAIL_BLOOD_BIN=${VULTIMAIL_BLOOD_BIN:?provide the built worker}
[[ -x $VULTIMAIL_BLOOD_BIN && $VULTIMAIL_BLOOD_BIN == /* ]]
d=$(mktemp -d /tmp/vm-mixed.XXXXXXXX)
trap 'rm -rf "$d"' EXIT
mkdir "$d/proton"
cp -R proton/{authenticated,blood,crypto,vmdb,vmhttp,transport} "$d/proton/"
mkdir "$d/dav-blood"
cp dav-blood/{package.lock,calendar.blood,timezone.blood,vcard.blood} "$d/dav-blood/"
# Use the mock owner for session storage, enrollment and all other services.
# Link its HTTP calls to a test-only copy of the actual transport.
cd "$d/proton"
sed 's/vm_auth_mail_upload/unused_mock_upload/' transport/upload_mock.c > upload.tmp
mv upload.tmp transport/upload_mock.c
sed -e 's/"upload_mock.c", "mock.c"/"upload_mock.c"/' \
    -e '/libs=.*vmcryptomock.*vmdb/c\
    http_dir=../vmhttp\
    source "$http_dir/link.sh"\
    libs="\\"vmcryptomock\\", \\"vmdb\\", $http_libs"
' transport/build.sh > build.tmp
mv build.tmp transport/build.sh
cd - >/dev/null
VM_BENCH_ROOT="$d/proton" go test -v -count=1 benchmarks/mcp_loopback_test.go
