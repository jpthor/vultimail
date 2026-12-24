#!/bin/bash
# Only OpenSSL remains external to the Blood and Go archives.
set -euo pipefail
[[ $# == 1 && $1 == /* && -d $1 ]]
out=$1
mkdir "$out/licenses"
for name in ssl crypto; do
    archive=$(cc -print-file-name="lib$name.a")
    [[ $archive == /* && -f $archive ]] || { echo "Missing lib$name.a" >&2; exit 1; }
    cp "$archive" "$out/libvm_$name.a"
done
for pkg in libssl-dev; do
    cp "/usr/share/doc/$pkg/copyright" "$out/licenses/$pkg-copyright"
done
cp /usr/share/common-licenses/Apache-2.0 "$out/licenses/"
