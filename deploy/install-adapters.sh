#!/bin/bash
# Called by install.sh --full. Keep third-party tools private to this installation.
set -euo pipefail
arch=$(dpkg --print-architecture)
case "$arch" in
  amd64)
    go_hash=625e6b3f7170876645a980a9c5813c1bba8b3182ba2d06f002b8dcbb599b9f1f
    rc_hash=00a1d8cb85552b7b07bb0416559b2e78fcf9c6926662a52682d81b5f20c90535 ;;
  arm64)
    go_hash=f9d17b1a3568a74cf5ff519f43de64dd6b90460fb0fc875324b3df8aba991428
    rc_hash=2f7d8b807e6ea638855129052c834ca23aa538d3ad7786e30b8ad1e97c5db47b ;;
  *) echo 'Full suite requires amd64 or arm64.' >&2; exit 1 ;;
esac
revision=dd9dcbe6912cada27848577a76ce3f97d8f870d3
rc=rclone-v1.73.2-linux-$arch
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
cd "$tmp"
fetch() {
  curl -q --proto '=https' --proto-redir '=https' -fsSL --retry 3 "$1" -o "$2"
  echo "$3  $2" | sha256sum -c -
}
fetch "https://downloads.rclone.org/v1.73.2/$rc.zip" r.zip "$rc_hash"
fetch "https://go.dev/dl/go1.26.12.linux-$arch.tar.gz" go.tgz "$go_hash"
fetch "https://codeload.github.com/develonrails/carbonate/tar.gz/$revision" c.tgz \
  36e74c9ed346fd4c8f811374f878609b48c57f25a3bfa21ba9dd17d245c950d6
tar -xzf go.tgz
tar -xzf c.tgz
unzip -q r.zip "$rc/rclone"
mkdir build
chown nobody build
chmod 711 "$tmp"
cd "carbonate-$revision"
setpriv --reuid=nobody --regid=nogroup --clear-groups --no-new-privs \
  env -i HOME="$tmp/build" PATH=/usr/bin:/bin CGO_ENABLED=0 GOTOOLCHAIN=local \
  "$tmp/go/bin/go" build -mod=readonly -trimpath -o "$tmp/build/carbonate" ./cmd/carbonate
cd ..
install -m 0755 build/carbonate "$rc/rclone" /opt/vultimail/
