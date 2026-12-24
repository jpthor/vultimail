#!/bin/bash
# Build separately linked stdio clients. The installed binary has no fixture path.
set -euo pipefail
cd "$(dirname "$0")"
mock=false
if [[ ${1:-} == --mock ]]; then mock=true; shift; fi
[[ $# == 1 && $1 == /* ]]
out=$1
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
cp tools/*.{blood,c,lock} "$stage/"
cd "$stage"
if "$mock"; then
    [[ $out == */vultimail-tools-mock ]]
    { echo '#define VM_TOOL_FIXTURE 1'; cat client.c; } > mock
    mv mock client.c
fi
if [[ -n ${VM_STATIC_LIBS:-} ]]; then
    cp "$VM_STATIC_LIBS/libvm_crypto.a" .
    sed -i 's/libs: \["crypto"\]/libs: ["vm_crypto","dl","pthread"], lib_dirs: ["."]/' package.blood
elif [[ $(uname -s) == Darwin ]]; then
    prefix=$(brew --prefix openssl@3)
    cp -R "$prefix/include/openssl" .
    cp "$prefix/lib/libcrypto.a" .
    sed -i '' 's/libs: \["crypto"\]/libs: ["crypto"], include_dirs: ["."], lib_dirs: ["."]/' package.blood
fi
blood pkg fetch
blood check
if "$mock"; then
    blood test
    blood test --seeds 2000 --tag generated
    blood test --asan --skip-tag generated
    blood test --release --skip-tag generated
fi
blood build --release -o "$out"
