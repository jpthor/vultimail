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
    '') cp proton/aliases/http.c "$stage/"; libs='"curl"' ;;
    *) exit 2 ;;
esac
if [[ -n ${VM_STATIC_LIBS:-} && -n $libs ]]; then
    cp -R "$VM_STATIC_LIBS"/{curl,libvm_{curl,ssl,crypto,z}.a} "$stage/"
    libs='"vm_curl", "vm_ssl", "vm_crypto", "vm_z", "dl", "pthread"'
fi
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
