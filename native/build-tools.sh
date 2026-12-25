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
cp tools/*.{blood,lock} "$stage/"
if "$mock"; then
    [[ $out == */vultimail-tools-mock ]]
    cp tools-relay-mock.blood "$stage/relay.blood"
fi
cd "$stage"
blood pkg fetch
blood check
if "$mock"; then
    blood test
    blood test --seeds 2000 --tag generated
    blood test --asan --skip-tag generated
    blood test --release --skip-tag generated
fi
blood build --release -o "$out"
