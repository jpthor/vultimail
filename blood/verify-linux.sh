#!/usr/bin/env bash
# Run from the trusted extracted release root, before running the worker.
# The manifest detects corruption and stale builds. Authenticate the release
# itself separately, as for install.sh and the bundled Python source.
set -euo pipefail
export LC_ALL=C
case "$(uname -sm)" in
  'Linux x86_64') arch=x86_64; machine=3e00 ;;
  'Linux aarch64') arch=arm64; machine=b700 ;;
  *) echo 'The Blood worker requires Linux x86-64 or arm64. Use --python-worker on other hosts.' >&2; exit 1 ;;
esac
release="dist/vultimail-blood-linux-$arch"
binary=${1:-$release}
[[ -f $binary && ! -L $binary && -f $release.manifest && ! -L $release.manifest ]] ||
  { echo "Missing $release or manifest. Use a trusted release, run blood/build-linux.sh before installation or select --python-worker." >&2; exit 1; }
read -r expected sources extra < "$release.manifest"
[[ $expected =~ ^[0-9a-f]{64}$ && $sources =~ ^[0-9a-f]{64}$ && -z $extra ]] ||
  { echo 'Invalid worker manifest.' >&2; exit 1; }
[[ $(sha256sum blood/*.blood | sha256sum | cut -d' ' -f1) == "$sources" ]] ||
  { echo 'Blood sources have changed. Rebuild the worker.' >&2; exit 1; }
[[ $(sha256sum "$binary" | cut -d' ' -f1) == "$expected" ]] ||
  { echo 'Blood worker digest mismatch.' >&2; exit 1; }
# ELF64, little endian, current version, and matching e_machine.
[[ $(od -An -tx1 -N7 "$binary" | tr -d ' \n') == 7f454c46020101 &&
   $(od -An -tx1 -j18 -N2 "$binary" | tr -d ' \n') == "$machine" ]] ||
  { echo 'Wrong worker binary format or architecture.' >&2; exit 1; }
