#!/bin/bash
# Build only HTTP(S) from patched distribution sources. No fallback to shared
# libraries: a missing development archive should fail the release.
set -euo pipefail
[[ $# == 1 && $1 == /* && -d $1 ]]
out=$1
mkdir "$out/licenses"
for name in ssl crypto sqlite3 z; do
    archive=$(cc -print-file-name="lib$name.a")
    [[ $archive == /* && -f $archive ]] || { echo "Missing lib$name.a" >&2; exit 1; }
    cp "$archive" "$out/libvm_$name.a"
done
for pkg in libssl-dev libsqlite3-dev zlib1g-dev; do
    cp "/usr/share/doc/$pkg/copyright" "$out/licenses/$pkg-copyright"
done
cp /usr/share/common-licenses/Apache-2.0 "$out/licenses/"
cd "$out"
if [[ -n ${VULTIMAIL_CURL_SOURCE:-} ]]; then
    [[ $VULTIMAIL_CURL_SOURCE == /* ]]
    cp -R "$VULTIMAIL_CURL_SOURCE" curl-source
else
    apt-get source curl
fi
sources=(curl-*/)
[[ ${#sources[@]} == 1 ]]
cd "${sources[0]}"
cp COPYING "$out/licenses/curl-COPYING"
cp -R include/curl "$out/"
./configure --disable-shared --enable-static --with-openssl --with-zlib \
    --with-ca-bundle=/etc/ssl/certs/ca-certificates.crt --without-ca-path \
    --without-libpsl --without-libidn2 --without-libssh --without-libssh2 \
    --without-librtmp --without-nghttp2 --without-brotli --without-zstd \
    --disable-ldap --disable-ldaps --disable-dict --disable-file --disable-ftp \
    --disable-gopher --disable-imap --disable-mqtt --disable-pop3 --disable-rtsp \
    --disable-smb --disable-smtp --disable-telnet --disable-tftp --disable-manual
make -C lib -j2
cp lib/.libs/libcurl.a "$out/libvm_curl.a"
# Confirm the distribution build did not silently pick up other optional libs.
printf '#include <curl/curl.h>\nint main(void){return !curl_easy_init();}\n' |
    cc -I"$out" -x c - -L"$out" -lvm_curl -lvm_ssl -lvm_crypto -lvm_z -ldl -pthread -o "$out/link-check"
