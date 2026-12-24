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
blood build vmdb --emit staticlib --rt-prefix vmdb --release --opt z \
    --emit-header ../build/vmdb.h -o ../build/libvmdb.a
