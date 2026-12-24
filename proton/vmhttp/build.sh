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
flags=()
if [[ $(uname -s) == Darwin ]]; then
    flags+=("-I$(brew --prefix openssl@3)/include" -mmacosx-version-min=15.0)
fi
"${CC:-cc}" -std=gnu11 -Wall -Wextra -Werror -O2 -I../build "${flags[@]}" -c exchange.c -o ../build/exchange.o
ar rcs ../build/libvmhttp.a ../build/exchange.o
if [[ " $* " == *" --check "* ]]; then
    if [[ $(uname -s) == Darwin ]]; then flags+=("-L$(brew --prefix openssl@3)/lib"); fi
    "${CC:-cc}" -std=gnu11 -DVM_TLS_TEST -I. -I../build "${flags[@]}" exchange.c fixture.c \
        ../build/libvmhttp.a -lssl -lcrypto -lpthread -lm -ldl -o ../build/check-exchange
    VM_TEST_EXCHANGE="$PWD/../build/check-exchange" go test -count=1 fixture_test.go
fi
