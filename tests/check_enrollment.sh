#!/bin/bash
# No live transport or GPG. Only the mock accepts this synthetic SRP fixture.
set -euo pipefail
bin=${VULTIMAIL_AUTH_MOCK_BIN:-"$PWD/proton/build/vultimail-auth-mock"}
[[ $EUID != 0 && $bin == /*/vultimail-auth-mock && -x $bin && ! -L $bin ]]
umask 077
work=$(mktemp -d /tmp/vm-owner-check.XXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
unset VULTIMAIL_AUTH_ENROLL
export VULTIMAIL_AUTH_DIR="$work/new" VULTIMAIL_MOCK_DIR="$work" VM_ENROLL_FIXTURE=1
mkdir "$work/new" "$work/imported"
uid=$(id -u)
fp=FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF
pin="{\"user_id\":\"fixture-owner\",\"fingerprint\":\"$fp\",\"address\":\"fixture@example.invalid\",\"worker_uid\":$((uid+1)),\"mail\":true,\"blocked_senders\":[\"@blocked.invalid\"]"
printf '%s}\n' "$pin" > "$work/profile"
printf '{"backend":"protonlite","protonlite":{"uid":%s,"token":"%064d","services":[],"grants":["content"],"folders":["INBOX","Archive"]}}\n' "$uid" 0 > "$work/legacy"
deny() {
    if "$bin" "$@" > "$work/out" 2>&1; then exit 1; fi
    [[ ! -s $work/out ]]
}
ln -s "$work/profile" "$work/link"
deny --init "$work/link"
chmod 0644 "$work/profile"
deny --init "$work/profile"
chmod 0600 "$work/profile"
"$bin" --init "$work/profile" > "$work/out" 2>&1
[[ ! -s $work/out && -f $work/new/policy.json && -f $work/new/worker.json ]]
deny --init "$work/profile"
if grep -Eq 'blocked|fingerprint|user_id' "$work/new/worker.json"; then exit 1; fi
login() {
    printf '{"username":"fixture@example.invalid","password":"offline-enrollment-fixture","totp":"%s"}\n' "$1" |
        "$bin" "$2" > "$work/out" 2>&1
}
target="$work/new/protonlite-session.$fp.gpg"
login 123456 --login
[[ ! -s $work/out && -f $target ]]
if login 123456 --login; then exit 1; fi
before=$(ls -di "$target")
if login 654321 --renew-login; then exit 1; fi
[[ ! -s $work/out && $(ls -di "$target") == "$before" ]]
login 123456 --renew-login
[[ ! -s $work/out && $(ls -di "$target") != "$before" ]]
export VULTIMAIL_AUTH_DIR="$work/imported"
printf '%s,"grants":["send"],"senders":["fixture@example.invalid"]}\n' "$pin" > "$work/over"
deny --migrate "$work/over" "$work/legacy"
deny --migrate "$work/profile" "$work/absent"
"$bin" --migrate "$work/profile" "$work/legacy" > "$work/out" 2>&1
[[ ! -s $work/out && -f $work/imported/policy.json && ! -e $work/imported/protonlite-session.$fp.gpg ]]
for file in "$work/imported/"{worker,policy}.json; do
    grep -q Archive "$file"
    grep -q content "$file"
    if grep -q '00000000000000000000000000000000' "$file"; then exit 1; fi
done
echo 'Native enrollment, renewal and migration fixture checks passed.'
