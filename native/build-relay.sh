#!/bin/bash
set -euo pipefail
[[ $# == 1 && $1 == /* ]]
out=$1
cd "$(dirname "$0")/relay"
export BLOOD_CPU=generic
stage=$(mktemp -d /tmp/vm-relay.XXXXXXXX)
trap 'rm -rf -- "$stage"' EXIT
blood pkg fetch
blood check
blood test
blood test --asan
blood test --release
blood build --release -o "$out"
cp package.blood package.lock "$stage/"
sed "s|/run/vultimail.sock|$stage/socket|" main.blood > "$stage/main.blood"
(cd "$stage" && blood pkg fetch && blood build --release -o test-relay)
RELAY_TEST_DIR="$stage" go test -count=1 relay_test.go
