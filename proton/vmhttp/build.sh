#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
export BLOOD_CPU=generic
mkdir -p ../build
blood pkg fetch
blood check
if [[ " $* " == *" --check "* ]]; then
    blood test --frozen
    blood test --asan
    blood test --release
fi
blood build vmhttp --emit staticlib --rt-prefix vmhttp --release \
    --emit-header ../build/vmhttp.h -o ../build/libvmhttp.a
if [[ " $* " == *" --check "* ]]; then
    # Only the offline archive may trust the synthetic CA or dial loopback.
    stage=$(mktemp -d)
    trap 'rm -rf "$stage"' EXIT
    cp ./*.blood package.lock "$stage/"
    sed 's/let fd=dial(host,until,port)/let fd=dial("127.0.0.1",until,Resolver.fixture())/; /fn load_roots(/,/^}/s/if std.os.target() is .Linux/if false/' exchange.blood >"$stage/exchange.blood"
    grep -Fq 'let fd=dial("127.0.0.1",until,Resolver.fixture())' "$stage/exchange.blood"
    sed '/extern service Resolver {/a\
    fn fixture()->u16 = "fixture_port";
' dial.blood >"$stage/dial.blood"
    sed 's/"vmhttp_\*"/"vmhttp_*", "fixture_port"/' package.blood >"$stage/package.blood"
    mkdir "$stage/archive"
    outdir=$(cd "$stage/archive" && pwd)
    (cd "$stage"; blood pkg fetch; blood check; blood build vmhttp --emit staticlib --rt-prefix vmhttp --release -o "$outdir/libvmhttp.a")
    flags=()
    if [[ $(uname -s) == Darwin ]]; then flags+=("-L$(brew --prefix openssl@3)/lib" -mmacosx-version-min=15.0); fi
    "${CC:-cc}" -std=gnu11 -I../build "${flags[@]}" fixture.c \
        "$outdir/libvmhttp.a" -lssl -lcrypto -lpthread -lm -ldl -o ../build/check-exchange
    VM_TEST_EXCHANGE="$PWD/../build/check-exchange" go test -count=1 fixture_test.go
fi
