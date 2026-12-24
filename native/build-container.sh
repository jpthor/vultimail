#!/bin/bash
set -euo pipefail
[[ $# == 1 && $1 == /* ]]
cd "$(dirname "$0")/container"
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
cp *.blood package.lock linux.c "$stage/"
# Validate the exact same policy as the installed worker before binding.
for file in ../../blood/{scope,policy,catalog}.blood; do
    sed '1s/namespace vultimail/namespace vmcontainer/' "$file" > "$stage/$(basename "$file")"
done
cd "$stage"
export BLOOD_CPU=generic
blood pkg fetch
blood check
blood test --frozen
blood test --seeds 2000 --tag generated
blood test --asan --skip-tag generated
blood test --release --skip-tag generated
[[ $(uname -s) == Linux ]] || { echo 'Container runtime requires Linux.' >&2; exit 1; }
blood build --release -o "$1"
