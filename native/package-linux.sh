#!/bin/bash
# Builds from source without Python or a configured account. Never activates services.
set -euo pipefail
cd "$(dirname "$0")/.."
export LC_ALL=C BLOOD_CPU=generic
case "$(uname -sm)" in
    'Linux x86_64') arch=x86_64; machine=3e00 ;;
    'Linux aarch64') arch=arm64; machine=b700 ;;
    *) exit 2 ;;
esac
# Also check extracted source releases with no Git metadata. Generated headers
# and dependency caches belong to the toolchains, outside the application.
find blood dav-blood native proton tests -type d \( -name .blood -o -path proton/build \) -prune \
    -o \( -type f -o -type l \) -print0 | native/check-sources.sh
# This package exists solely to expose the upstream APIs through cgo.
# The owner must not start compiling fixture or provider logic into it.
bridge_sources=$(GOWORK=off go -C proton/crypto list -mod=readonly \
    -f '{{range .GoFiles}}{{println .}}{{end}}{{range .CgoFiles}}{{println .}}{{end}}' .)
if [[ $bridge_sources != binding.go ]]; then
    echo 'Unexpected production Go source in the Proton library binding.' >&2
    exit 1
fi
production_packages=$(GOWORK=off go -C proton/crypto list -mod=readonly -deps .)
# Keep network, process, filesystem and provider policy out of the adapter.
imports=$(GOWORK=off go -C proton/crypto list -mod=readonly -f '{{range .Imports}}{{println .}}{{end}}' .)
while IFS= read -r module; do
    case "$module" in
        C|bytes|crypto/rand|encoding/base64|encoding/json|io|runtime/cgo|sync|unicode/utf8|unsafe|\
        github.com/ProtonMail/go-crypto/openpgp/packet|github.com/ProtonMail/go-srp|\
        github.com/ProtonMail/gopenpgp/v2/crypto) ;;
        *) printf 'Unexpected direct dependency of Proton binding %q\n' "$module" >&2; exit 1 ;;
    esac
done <<<"$imports"
if grep -Fxq 'vultimail.local/proton/crypto/internal/interop' <<<"$production_packages"; then
    echo 'The production crypto bridge includes the SQLite test adapter.' >&2
    exit 1
fi
mkdir -p dist
stage=$(mktemp -d dist/.native.XXXXXXXX)
trap 'rm -rf -- "$stage"' EXIT
export VM_STATIC_LIBS="$PWD/$stage/static"
mkdir "$VM_STATIC_LIBS"
root="$stage/vultimail-native"
mkdir -p "$root"/{libexec,systemd/user,systemd/system,licenses}
native/build-container.sh "$PWD/$root/libexec/vultimail-container"
native/build-installer.sh "$PWD/$root/install"
native/static-libs.sh "$VM_STATIC_LIBS"
(cd native/alias-fixture && blood check && blood test && blood build --release -o ../../dist/test-alias-peer)
blood/build-linux.sh
blood/verify-linux.sh
tests/verify_worker.sh
proton/transport/build.sh --mock --check
export VULTIMAIL_AUTH_MOCK_BIN="$PWD/proton/build/vultimail-auth-mock"
export VULTIMAIL_BLOOD_BIN="$PWD/dist/vultimail-blood-linux-$arch"
tests/check_enrollment.sh
tests/check_native_mcp.sh
proton/transport/build.sh
proton/aliases/build.sh --mock
tests/check_aliases.sh
proton/aliases/build.sh
(cd dav-blood && blood pkg fetch && blood check && blood test && blood test --seeds 2000 && blood test --asan && blood test --release && blood build --release -o davpilot)
VULTIDAV_BLOOD_BIN="$PWD/dav-blood/davpilot" go test -count=1 dav-blood/gateway_test.go
VULTIDAV_BLOOD_BIN="$PWD/dav-blood/davpilot" GOWORK=off go -C proton/crypto test -tags vmfixture -mod=readonly -count=1 .
native/build-tools.sh --mock "$PWD/$stage/vultimail-tools-mock"
for suite in native/tools/*_test.go; do
    VULTIMAIL_TOOLS_MOCK_BIN="$PWD/$stage/vultimail-tools-mock" go test -count=1 "$suite"
done
install -m755 "dist/vultimail-blood-linux-$arch" "$root/libexec/vultimail-blood"
install -m755 proton/build/vultimail-{auth,aliases} "$root/libexec/"
native/build-tools.sh "$PWD/$root/libexec/vultimail-tools"
if grep -aq VULTIMAIL_TOOLS_RELAY "$root/libexec/vultimail-tools"; then exit 1; fi
install -m755 dav-blood/davpilot "$root/libexec/vultimail-dav-blood"
native/build-relay.sh "$PWD/$root/vultimail-mcp"
for file in "$root/install" "$root/vultimail-mcp" "$root"/libexec/*; do
    [[ $(od -An -tx1 -j18 -N2 "$file" | tr -d ' \n') == "$machine" ]]
    readelf -d "$file" > "$stage/linked"
    if grep '(NEEDED)' "$stage/linked" | grep -Ev '\[(lib(c|m|dl|pthread|rt|gcc_s|resolv)|ld-linux[-a-z0-9_]+)\.so\.[0-9]+\]'; then
        echo "Unexpected shared dependency in $file" >&2
        exit 1
    fi
done
install -m644 proton/deploy/vultimail-{auth.service,auth@.service,aliases.socket,aliases@.service} dav-blood/deploy/vultimail-dav-blood.service "$root/systemd/user/"
install -m644 native/system/* "$root/systemd/system/"
install -m755 native/stage.sh native/offline.sh "$root/"
native/package-guides.sh "$root"
install -m644 "$VM_STATIC_LIBS"/licenses/* "$root/licenses/"
install -m644 proton/vmdb/Blood-LICENSE proton/LICENSE proton/crypto/GO-SRP-LICENSE.txt deploy/PROTONLITE-NOTICES.md "$root/licenses/"
(cd proton/crypto && GOWORK=off go list -mod=readonly -deps -f '{{with .Module}}{{if not .Main}}{{.Path}} {{.Version}} {{.Dir}}{{end}}{{end}}' . | sort -u) > "$stage/modules"
while read -r module version directory; do
    [[ -n $module ]] || continue
    printf '%s %s\n' "$module" "$version" >> "$root/licenses/modules.txt"
    for license in "$directory"/{LICENSE*,COPYING*,NOTICE*}; do
        [[ -f $license ]] || continue
        install -m644 "$license" "$root/licenses/${module//\//_}-${license##*/}"
    done
done < "$stage/modules"
install -m644 "$(go env GOROOT)/LICENSE" "$root/licenses/Go-LICENSE"
(cd "$root" && sha256sum install stage.sh offline.sh vultimail-mcp libexec/* systemd/system/* systemd/user/* licenses/* *.md Caddyfile mcp.example.json native/*.md dav-blood/{README.md,deploy/*} proton/{*.md,aliases/*.md,deploy/*,transport/*.md} > SHA256SUMS)
native/check-package.sh "$root"
dest="$PWD/$stage/check"
(cd "$root" && ./install --stage "$dest" fixture)
[[ -x $stage/check/home/fixture/.local/libexec/vultimail-auth ]]
cmp "$root/libexec/vultimail-container" "$dest/opt/vultimail-native/libexec/vultimail-container"
[[ -x $stage/check/opt/vultimail-native/libexec/vultimail-blood && -x $stage/check/opt/vultimail-native/libexec/vultimail-tools ]]
archive="dist/vultimail-native-linux-$arch.tar.gz"
tar --owner=0 --group=0 --numeric-owner --sort=name --mtime=@0 -C "$stage" -cf - vultimail-native | gzip -9n > "$stage/package"
mkdir "$stage/extracted"
tar -xzf "$stage/package" -C "$stage/extracted"
native/check-package.sh "$stage/extracted/vultimail-native"
mv -fT "$stage/package" "$archive"
sha256sum "$archive" | tee "$archive.sha256"
