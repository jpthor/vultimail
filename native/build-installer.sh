#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/installer"
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
cp *.blood package.lock "$stage/"
for file in ../../blood/{scope,policy,catalog}.blood; do
    sed "1s/namespace vultimail/namespace vminstall/" "$file" > "$stage/$(basename "$file")"
done
cd "$stage"
export BLOOD_CPU=generic
blood pkg fetch
blood check
blood test --frozen
blood test --seeds 2000 --tag generated
blood test --asan --skip-tag generated
blood test --release --skip-tag generated
blood build --release -o "$1"
