#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/../.."
[[ $(blood --version) == 'blood 0.0.22 '* ]]
export BLOOD_CPU=generic
mkdir -p proton/build
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
out="$PWD/proton/build/vultimail-aliases"
# Use the exact same argument schema, defaulting and permission map as MCP.
cp blood/*.blood proton/blood/package.lock "$stage/"
sed 's/^pub fn main(/fn worker_main(/' blood/main.blood > "$stage/main.blood"
sed 's/^namespace proton$/namespace vultimail/' proton/blood/aliases.blood > "$stage/aliases.blood"
cp proton/aliases/*.blood "$stage/"
case ${1:-} in
    --mock) cp proton/aliases/mock.c "$stage/http.c"; out="$out-mock"; libs='' ;;
    "") cp proton/aliases/http.c "$stage/"
        http_dir=proton/vmhttp
        "$http_dir/build.sh"
        source "$http_dir/link.sh"
        libs=$http_libs ;;
    *) exit 2 ;;
esac
cd "$stage"
cat >package.blood <<EOF2
Package {
    name: "vultimail"
    version: "0.1.0"
    entry: "vultimail.main"
    ffi: .Some { value: Ffi {
        symbols: ["vm_alias_fetch"]
        common: Link { c_sources: ["http.c"], include_dirs: ["."], lib_dirs: ["."], libs: [$libs] }
    } }
    test_deps: [Dep { name: "verify", source: .Blood }]
}
EOF2
blood pkg fetch
blood check
blood test
blood test --release
blood test --asan
blood build --release -o "$out"
