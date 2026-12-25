#!/bin/bash
# Add loopback fixtures without placing test connectors in the Go module.
set -euo pipefail
cd "$(dirname "$0")"
file=$(mktemp)
trap 'rm -f "$file"' EXIT
root=$(cd ../crypto && pwd -P)
printf '{"Replace":{"%s/drive_fixture.c":"%s/drive_fixture.c","%s/drive_tls_test.go":"%s/drive_test.go"}}' \
    "$root" "$PWD" "$root" "$PWD" >"$file"
export CGO_LDFLAGS="-L$PWD/../build/fixture ${CGO_LDFLAGS:-}"
export CGO_CFLAGS="${CGO_CFLAGS:-} -I$PWD/../build"
if [[ $(uname -s) == Darwin ]]; then
    prefix=$(brew --prefix openssl@3)
    export CGO_CFLAGS="$CGO_CFLAGS -I$prefix/include"
    export CGO_LDFLAGS="${CGO_LDFLAGS:-} -L$prefix/lib"
fi
go -C ../crypto test -overlay="$file" -count=1 -mod=readonly -run '^TestDriveTLSFixture$' -v .
