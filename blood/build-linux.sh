#!/usr/bin/env bash
# Build the local worker from a clean copy. No privileged installation or network.
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
export LC_ALL=C BLOOD_CPU=generic
case "$(uname -sm)" in
  'Linux x86_64') arch=x86_64 ;;
  'Linux aarch64') arch=arm64 ;;
  *) echo 'Build on an x86-64 or arm64 Linux host.' >&2; exit 1 ;;
esac
[[ $(blood --version) == 'blood 0.0.22 '* ]] ||
  { echo 'Put the verified Blood 0.0.22 compiler on PATH.' >&2; exit 1; }
mkdir -p dist
stage=$(mktemp -d dist/.blood-build.XXXXXXXX)
trap 'rm -rf -- "$stage"' EXIT
mkdir "$stage/blood"
cp blood/*.blood "$stage/blood/"
output="vultimail-blood-linux-$arch"
(
  cd "$stage"
  src=$(sha256sum blood/*.blood | sha256sum | cut -d' ' -f1)
  cd blood
  blood check
  blood lint
  blood test --release
  blood build --release -o "../$output"
  cd ..
  # Keep the Ubuntu 22.04 and Debian 12 minimums even on newer builders.
  readelf --version-info "$output" > glibc-versions
  max=$(grep -Eo 'GLIBC_[0-9]+\.[0-9]+(\.[0-9]+)?' glibc-versions | sort -Vu | tail -1)
  [[ $(printf '%s\n' GLIBC_2.35 "$max" | sort -V | tail -1) == GLIBC_2.35 ]] ||
    { echo "Worker requires $max. Rebuild against glibc 2.35 or earlier." >&2; exit 1; }
  digest=$(sha256sum "$output" | cut -d' ' -f1)
  printf '%s %s\n' "$digest" "$src" > "$output.manifest"
)
mv -fT "$stage/$output" "dist/$output"
mv -fT "$stage/$output.manifest" "dist/$output.manifest"
sha256sum "dist/$output"
