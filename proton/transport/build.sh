#!/bin/bash
# Stage the authenticated entry point separately from the stdio SDK runner.
set -euo pipefail
cd "$(dirname "$0")"
[[ $(blood --version) == 'blood 0.0.22 '* ]] || { echo "Expected Blood 0.0.22" >&2; exit 1; }
export BLOOD_CPU=generic
if [[ $(uname -s) == Darwin ]]; then
    # Match Blood 0.0.22's Mach-O deployment target for cgo object files.
    export CGO_CFLAGS="${CGO_CFLAGS:--O2 -g} -mmacosx-version-min=15.0"
    export CGO_LDFLAGS="${CGO_LDFLAGS:--O2 -g} -mmacosx-version-min=15.0"
fi
mock=false
check=false
for arg in "$@"; do
    case "$arg" in
        --mock) mock=true ;;
        --check) check=true ;;
        *) echo "Usage: $0 [--mock] [--check]" >&2; exit 2 ;;
    esac
done
mkdir -p ../build
outdir=$(cd ../build && pwd)
../vmdb/build.sh "$@"
if ! "$mock" || "$check"; then ../vmhttp/build.sh "$@"; fi
if [[ $(uname -s) == Darwin ]]; then export CGO_LDFLAGS="$CGO_LDFLAGS -L$(brew --prefix openssl@3)/lib"; fi
out="$outdir/vultimail-auth"
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
cp ../build/libvmdb.a "$stage/"
if "$check"; then
    "${CC:-cc}" -std=c11 -Wall -Wextra -Werror test_response.c -o "$stage/response-test"
    "$stage/response-test"
fi
for file in ../blood/*.blood; do
    case "$file" in
        */runner.blood|*/package.blood) continue ;;
    esac
    cp "$file" "$stage/"
done
cp ../../dav-blood/package.lock https*.blood ../authenticated/*.blood "$stage/"
# Share the pure UTC recurrence parser and interval arithmetic with DAV.
sed "1s/namespace davpilot/namespace proton/" ../../dav-blood/calendar.blood > "$stage/calendar.blood"
sed "1s/namespace davpilot/namespace proton/" ../../dav-blood/timezone.blood > "$stage/timezone.blood"
sed "1s/namespace davpilot/namespace proton/" ../../dav-blood/vcard.blood > "$stage/vcard.blood"
sources=""
if "$mock"; then
    out="$out-mock"
    cp ../authenticated/fixtures/protect.blood "$stage/protect.blood"
    cp ../authenticated/fixtures/packet.blood "$stage/"
    sed '/let args=std.os.args()/a\
        if args.len()==1 && args[0]=="--fixture-packet" {return packet_vector()}
' ../authenticated/main.blood > "$stage/main.blood"
    cp ../authenticated/fixtures/drive_io.blood "$stage/drive_io.blood"
    cp ../authenticated/fixtures/member_post.blood "$stage/member_post.blood"
    cp response.h mock.c upload_mock.c "$stage/"
    sources='"upload_mock.c", "mock.c"'
    (cd ../crypto && GOFLAGS= GOWORK=off go build -mod=readonly -tags vmfixture -buildmode=c-archive -o "$outdir/libvmcryptomock.a" .)
    cp ../build/libvmcryptomock.a "$stage/"
    libs='"vmcryptomock", "vmdb", "m"'
else
    (cd ../authenticated/tty && blood check && blood build ownertty --emit staticlib --rt-prefix ownertty --release -o "$stage/libownertty.a")
    (cd ../crypto && GOFLAGS= GOWORK=off go build -mod=readonly -buildmode=c-archive -o "$outdir/libvmcrypto.a" .)
    cp ../build/libvmcrypto.a "$stage/"
    http_dir=../vmhttp
    source "$http_dir/link.sh"
    libs="\"ownertty\", \"vmcrypto\", \"vmdb\", $http_libs"
fi
cat > "$stage/package.blood" <<EOF
Package {
    name: "proton"
    version: "0.1.0"
    entry: "proton.main"
    ffi: .Some { value: Ffi {
        symbols: ["vm_proton_https", "vm_proton_finish", "vm_proton_drop", "vm_proton_invite", "vm_proton_drive", "bsqlite_*", "vmdb_thread_*", "vm_auth_*", "vultimail_proton_call", "getuid", "setrlimit", "geteuid", "fstatfs"]
        common: Link { c_sources: [$sources], include_dirs: ["."], lib_dirs: ["."], libs: [$libs] }
        macos: Link { frameworks: ["CoreFoundation", "Security"], libs: ["resolv"] }
        linux: Link { libs: ["pthread","dl"] }
    } }
    test_deps: [Dep { name: "verify", source: .Blood }]
    deps: [Dep { name: "time", source: .Blood, caps: [.Fs] }]
}
EOF
cd "$stage"
blood pkg fetch
blood check
if "$check"; then
    blood test
    blood test --seeds 2000 --tag generated
    blood test --fuzz 500 --tag generated
    blood test --asan --skip-tag generated
    blood test --release --skip-tag generated
fi
blood build proton.main --release -o "$out"
if "$mock" && "$check"; then
    # Exercise the shipped Blood packet paths against independent upstream
    # vectors. The synthetic entry point exists only in the mock executable.
    (cd "$outdir/../crypto" && VULTIMAIL_AUTH_MOCK_BIN="$out" GOFLAGS= GOWORK=off \
        go test -mod=readonly -tags vmfixture -count=1 \
        -run '^(TestDriveInvitationSigning|TestCalendarSeal|TestOutgoingBridge|TestOutgoingAttachment|TestPacketBridge|TestCardSeal|TestMailboxDerivationAndConfirmation)$' .)
fi
