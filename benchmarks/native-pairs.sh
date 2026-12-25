#!/bin/bash
# Run on two already-built Linux source trees with synthetic fixtures only.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
before=$(realpath "$1")
after=$(realpath "$2")
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export GOWORK=off
# Keep test sources out of each build and measure the issuer lookup used by each revision.
for side in before after; do
    root=${!side}
    if [[ -f $root/proton/authenticated/member_store.blood ]]; then
        stage="$tmp/$side-source"
        mkdir "$stage"
        cp "$root/proton/authenticated/member_store.blood" "$here/current-db.blood" "$root/proton/build/libvmdb.a" "$stage/"
        cat >"$stage/package.blood" <<'MANIFEST'
Package {
    name: "proton"
    entry: "proton.main"
    ffi: .Some {value:Ffi {
        symbols: ["bsqlite_*","vmdb_thread_*"]
        common: Link {lib_dirs:["."], libs:["vmdb","m"]}
    }}
}
MANIFEST
        (cd "$stage" && blood check && BLOOD_CPU=generic blood build --release -o "$tmp/$side") >&2
        continue
    fi
    driver=native-db.go.txt
    if grep -q '^func currentIssuer(' "$root/proton/crypto/dav_invite.go"; then driver=current-db.go.txt; fi
    printf '{"Replace":{"%s/proton/crypto/perf_test.go":"%s/%s"}}' "$root" "$here" "$driver" >"$tmp/$side.json"
    go -C "$root/proton/crypto" test -overlay="$tmp/$side.json" -tags vmfixture -c -o "$tmp/$side"
done
# Use the same gateway fixture and validate every status, owner call and response.
sed '/\/\/ An unchanged collection can retain/i\
    startTiming := time.Now()\
    for i:=0; i<200; i++ { if report(query,true,confirmed,207)!=first {t.Fatal("changed")} }\
    fmt.Println("report",time.Since(startTiming).Nanoseconds()/200)\
    statusBytes, statusErr := os.ReadFile(fmt.Sprintf("/proc/%d/status",cmd.Process.Pid))\
    must(statusErr)\
    fmt.Println("peak",strings.Fields(strings.Split(string(statusBytes),"VmHWM:")[1])[0])
' "$after/dav-blood/gateway_test.go" >"$tmp/perf_test.go"
grep -q startTiming "$tmp/perf_test.go"
go test -c -o "$tmp/gateway" "$tmp/perf_test.go"
echo 'pair,side,case,ns_per_op,peak_kib'
for pair in {0..10}; do
    order=(before after)
    if ((pair%2)); then order=(after before); fi
    for side in "${order[@]}"; do
        root=${!side}
        export VULTIDAV_BLOOD_BIN="$root/dav-blood/davpilot"
        for kind in issuer report; do
            cmd=("$tmp/$side" -test.run '^TestTimedIssuer$')
            if [[ $kind == report ]]; then cmd=("$tmp/gateway" -test.run '^TestPinnedGateway$'); fi
            /usr/bin/time -o "$tmp/rss" -f '%M' "${cmd[@]}" >"$tmp/out" || { cat "$tmp/out" >&2; exit 1; }
            ns=$(awk -v k="$kind" '$1==k {print $2}' "$tmp/out")
            [[ $ns =~ ^[0-9]+$ ]]
            peak=$(cat "$tmp/rss")
            if [[ $kind == report ]]; then peak=$(awk '$1=="peak" {print $2}' "$tmp/out"); fi
            [[ $peak =~ ^[0-9]+$ ]]
            if ((pair)); then echo "$pair,$side,$kind,$ns,$peak"; fi
        done
    done
done
