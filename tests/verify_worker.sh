#!/bin/bash
# Use the pinned test-only dependency without adding it to the release worker.
set -euo pipefail
cd "$(dirname "$0")/.."
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
cp blood/*.blood tests/worker_verify.blood proton/blood/package.lock "$stage/"
sed '/^}/i\
    test_deps: [Dep { name: "verify", source: .Blood }]
' blood/package.blood > "$stage/package.blood"
cd "$stage"
blood pkg fetch
blood check
blood test --frozen -k "worker discovery respects"
