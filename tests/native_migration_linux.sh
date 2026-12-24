#!/bin/bash
# Only in a disposable systemd guest. Pass an extracted native package directory.
set -euo pipefail
[[ $EUID == 0 && ${1:-} == --disposable-guest && ! -e /opt/vultimail-native && ! -e /etc/vultimail-native ]] || exit 2
cd "$2"
bot=$3
owner=$4
uid=$(id -u "$owner")
umask 077
[[ ! -e /etc/vultimail/config.json ]]
old=$(printf 'a%.0s' {1..64})
new=$(printf 'b%.0s' {1..64})
worker() {
    printf '{"backend":"protonlite","protonlite":{"uid":%s,"token":"%s","services":[],"folders":["INBOX"],"grants":%s}}\n' "$uid" "$1" "$2"
}
worker "$old" '["content"]' >/etc/vultimail/config.json
before=$(sha256sum /etc/vultimail/config.json)
umask 022
./install "$bot" --owner "$owner" --migrate
admin=/opt/vultimail-native/install
policy=$("$admin" --export-policy)
[[ $policy == *content* && $policy != *"$old"* ]]
if worker "$old" '[]' | "$admin" --configure; then exit 1; fi
if worker "$new" '["content","organize"]' | "$admin" --configure; then exit 1; fi
worker "$new" '["content"]' | "$admin" --configure
if worker "$new" '[]' | "$admin" --configure; then exit 1; fi
[[ $(stat -c '%a:%U' /etc/vultimail-native/config.json) == 600:root ]]
[[ $(sha256sum /etc/vultimail/config.json) == "$before" ]]
grep -Fxq 'LoadCredential=config.json:/etc/vultimail-native/config.json' /etc/systemd/system/vultimail-native@.service
systemd-analyze verify /etc/systemd/system/vultimail-native{.socket,@.service}
if systemctl is-active --quiet vultimail-native.socket; then exit 1; fi
echo "Migration redaction, permission bounds, token rotation and overwrite refusal passed."
