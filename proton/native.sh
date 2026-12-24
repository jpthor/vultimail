#!/bin/bash
# No Python interpreter or wheel required. Builds two local, offline programs.
set -euo pipefail
cd "$(dirname "$0")"
[[ $(blood --version) == 'blood 0.0.22 '* ]] || { echo "Expected Blood 0.0.22" >&2; exit 1; }
export BLOOD_CPU=generic
mkdir -p build
out="$PWD/build"
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
cd blood
blood pkg fetch
blood check
blood test
blood test --seeds 2000 --tag generated
blood test --fuzz 500 --tag generated
blood test --release --skip-tag generated
blood test --asan --skip-tag generated
blood build proton.main --release -o "$out/vultimail-sdk"
# Blood 0.0.22 provisions the Random capability at main. Select the
# socket entry point in a separate project so stdio cannot enter server mode.
for f in *.blood package.lock; do
  if [[ "$f" != runner.blood ]]; then cp "$f" "$stage/"; fi
done
cp ../owner-entry.txt "$stage/main.blood"
cd "$stage"
blood pkg fetch
blood check
blood build proton.main --release -o "$out/vultimail-owner"
