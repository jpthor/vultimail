#!/usr/bin/env bash
# Package the checked-out source plus the matching verified worker, locally.
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
blood/verify-linux.sh
case $(uname -m) in
  x86_64) arch=x86_64 ;;
  aarch64) arch=arm64 ;;
esac
worker="dist/vultimail-blood-linux-$arch"
release="dist/VultiMail-linux-$arch.tar.gz"
tmp=$(mktemp dist/.worker-package.XXXXXXXX)
trap 'rm -f -- "$tmp"' EXIT
git ls-files --error-unmatch blood/main.blood blood/verify-linux.sh >/dev/null
{
  git ls-files -z
  printf '%s\0' "$worker" "$worker.manifest"
} | tar --null --no-recursion --transform='s,^,VultiMail/,' \
      --owner=0 --group=0 --numeric-owner --mtime="@$(git log -1 --format=%ct)" \
      -cf - -T - | gzip -n > "$tmp"
chmod 0644 "$tmp"
mv -fT "$tmp" "$release"
sha256sum "$release"
