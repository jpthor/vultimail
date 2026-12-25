#!/bin/bash
# No live transport or GPG. Only the mock accepts this synthetic SRP fixture.
set -euo pipefail
bin=${VULTIMAIL_AUTH_MOCK_BIN:-"$PWD/proton/build/vultimail-auth-mock"}
[[ $EUID != 0 && $bin == /*/vultimail-auth-mock && -x $bin && ! -L $bin ]]
umask 077
work=$(mktemp -d /tmp/vm-owner-check.XXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
(cd proton/authenticated/tty && blood check && blood build ownertty --emit staticlib --rt-prefix ownertty --release -o "$work/libownertty.a")
"${CC:-cc}" -std=gnu11 -Wall -Wextra -Werror tests/owner_tty.c "$work/libownertty.a" -lm -lpthread -ldl -lutil -o "$work/owner-tty"
"$work/owner-tty"
unset VULTIMAIL_AUTH_ENROLL
export VULTIMAIL_AUTH_DIR="$work/new" VULTIMAIL_MOCK_DIR="$work" VM_ENROLL_FIXTURE=1
mkdir "$work/new" "$work/imported"
uid=$(id -u)
fp=FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF
pin="{\"user_id\":\"fixture-owner\",\"fingerprint\":\"$fp\",\"address\":\"fixture@example.invalid\",\"worker_uid\":$((uid+1)),\"mail\":true,\"blocked_senders\":[\"@blocked.invalid\"]"
printf '%s,"calendar_id":"original","worker_calendar":true,"worker_event_edit":true}\n' "$pin" > "$work/profile"
printf '%s\n' '{"Code":1000,"Calendars":[{"ID":"original","Name":"Mine","Owner":{"Email":"fixture@example.invalid"},"Members":["Private"]},{"ID":"team","Name":"Team","Owner":"admin@example.invalid"}]}' > "$work/calendars.json"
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
grep -Fq '"event_delete":false' "$work/new/worker.json"
deny --init "$work/profile"
if grep -Eq 'blocked|fingerprint|user_id' "$work/new/worker.json"; then exit 1; fi
login() {
    printf '{"username":"fixture@example.invalid","password":"offline-enrollment-fixture","totp":"%s"}\n' "$1" |
        "$bin" "$2" > "$work/out" 2>&1
}
target="$work/new/protonlite-session.$fp.gpg"
failure() {
    export VM_MOCK_HV="$1"
    login 123456 --login && exit 1
    [[ $? == 5 && ! -e $target && $(cat "$work/out") == "Private login failed at $2." ]]
}
failure decline 'human verification cancelled or terminal unavailable'
failure reject 'credentials rejected'
failure invalid 'human verification rejected'
failure limit 'rate limit'
failure users 'repeated human verification'
export VM_MOCK_HV=confirm
login 123456 --login
unset VM_MOCK_HV
[[ ! -s $work/out && -f $target ]]
if login 123456 --login; then exit 1; fi
before=$(ls -di "$target")
if login 654321 --renew-login; then exit 1; fi
[[ $(cat "$work/out") == 'Private login failed at transport during second factor.' && $(ls -di "$target") == "$before" ]]
mv "$work/calendars.json" "$work/missing"
if login 123456 --renew-login; then exit 1; fi
[[ $(cat "$work/out") == 'Private login failed at approved sender or calendar inventory.' && $(ls -di "$target") == "$before" ]]
mv "$work/missing" "$work/calendars.json"
export VM_MOCK_HV=salts
login 123456 --renew-login
unset VM_MOCK_HV
[[ ! -s $work/out && $(ls -di "$target") != "$before" ]]
unset VM_ENROLL_FIXTURE
printf '%s\n' '{"Code":1000,"User":{"ID":"fixture-owner"}}' > "$work/users.json"
printf '%s\n' '{"Code":1000,"Addresses":[{"Email":"fixture@example.invalid","Status":1,"Send":1,"Keys":[{"ID":"private-key-id","Primary":1,"PrivateKey":"fixture"}]}]}' > "$work/addresses.json"
"$bin" --unlock
"$bin" --check-access
"$bin" --identity > "$work/out"
grep -Fq '"senders":["fixture@example.invalid"],"calendars":[]' "$work/out"
"$bin" --calendars > "$work/out"
grep -Fq '"name":"Team"' "$work/out"
if grep -Eq 'admin@|private-key-id|Members|Private' "$work/out"; then exit 1; fi
"$bin" --calendar-inventory > "$work/out"
grep -Fq '"owner":"admin@example.invalid"' "$work/out"
if grep -Eq 'senders|private-key-id|Members|Private' "$work/out"; then exit 1; fi
printf '%s\n' '{"user_id":"fixture-owner","previous":{"default":"original"},"selected":["team","original"]}' > "$work/pins"
"$bin" --select-calendars "$work/pins"
grep -Fq '"calendar_id":"team"' "$work/new/policy.json"
grep -Fq '"calendar-2":"original"' "$work/new/policy.json"
deny --select-calendars "$work/pins"
printf '%s\n' '{"user_id":"fixture-owner","previous":{"default":"team","calendar-2":"original"},"selected":["team"]}' > "$work/pins"
"$bin" --select-calendars "$work/pins"
printf '%s\n' '{"user_id":"fixture-owner","previous":{"default":"team"},"selected":["team","original"]}' > "$work/pins"
"$bin" --select-calendars "$work/pins"
grep -Fq '"calendar-3":"original"' "$work/new/policy.json"
"$bin" --check-access
# Owner updates check both sides of the handoff and never issue a new token.
for name in policy worker; do cp "$work/new/$name.json" "$work/$name.before"; done
printf '%s\n' '{"user_id":"fixture-owner","previous":[],"address":"extra@example.invalid"}' > "$work/sender"
printf '%s\n' '{"user_id":"fixture-owner","previous":[],"enable":true}' > "$work/filters"
deny --refresh-senders "$work/sender"
cp "$work/addresses.json" "$work/primary"
printf '%s\n' '{"Code":1000,"Addresses":[{"Email":"fixture@example.invalid","Status":1,"Send":1,"Keys":[{}]},{"Email":"extra@example.invalid","Status":1,"Send":1,"Keys":[{}]}]}' > "$work/addresses.json"
deny --refresh-senders "$work/sender"
printf '%s\n' '{"Code":1000,"Addresses":[{"Email":"fixture@example.invalid","Status":1,"Send":1,"Keys":[{"Primary":1,"PrivateKey":"test"}]},{"Email":"extra@example.invalid","Status":1,"Send":1,"Keys":[{"Primary":1,"PrivateKey":"test"}]}]}' > "$work/addresses.json"
cp "$work/addresses.json" "$work/all"
silent() {
    "$bin" "$@" > "$work/out" 2>&1
    [[ ! -s $work/out ]]
}
silent --refresh-senders "$work/sender"
deny --refresh-senders "$work/sender"
deny --enable-filters "$work/filters"
deny --select-calendars "$work/pins"
silent --check-access
for name in policy worker; do grep -q 'extra@example.invalid' "$work/new/$name.json"; done
# Address is disabled during review. The second check must restore both files.
cp "$work/primary" "$work/addresses.json"
deny --check-access
for name in policy worker; do cmp "$work/new/$name.json" "$work/$name.before"; done
[[ ! -e $work/new/access.pending ]]
cp "$work/all" "$work/addresses.json"
silent --refresh-senders "$work/sender"
silent --commit-access
deny --commit-access
deny --refresh-senders "$work/sender"
cp "$work/new/worker.json" "$work/worker.after"
silent --enable-filters "$work/filters"
silent --rollback-access
if grep -q filters "$work/new/worker.json"; then exit 1; fi
silent --enable-filters "$work/filters"
# Simulate an interrupted two-file update and recover it without a service call.
cp "$work/worker.before" "$work/new/worker.json"
deny --commit-access
deny --rollback-access
cp "$work/worker.after" "$work/new/worker.json"
silent --rollback-access
silent --enable-filters "$work/filters"
silent --commit-access
silent --check-access
grep -Fq '"event_delete":false' "$work/new/worker.json"
grep -Fq '"calendar-3":"original"' "$work/new/policy.json"
grep -Fq '@blocked.invalid' "$work/new/policy.json"
for name in policy worker; do
    grep -q 'extra@example.invalid' "$work/new/$name.json"
    grep -q filters "$work/new/$name.json"
done
printf '%s\n' '{}' > "$work/new/worker.json"
deny --enable-filters "$work/filters"
deny --check-access
deny --calendar-inventory extra
export VULTIMAIL_AUTH_DIR="$work/imported"
printf '%s}\n' "$pin" > "$work/profile"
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
# A dedicated owner enrolls through the same mock SRP peer without a
# shared worker handoff. A plan for a vanished calendar cannot be exported.
export VULTIMAIL_AUTH_DIR="$work/family" VM_ENROLL_FIXTURE=1
mkdir "$work/family" "$work/dav"
printf '{"user_id":"fixture-owner","fingerprint":"%s","address":"fixture@example.invalid","contacts":true,"calendar_id":"original","blocked_senders":[]}\n' "$fp" > "$work/family-profile"
silent --init-dav "$work/family-profile"
[[ -f $work/family/policy.json && ! -e $work/family/worker.json ]]
login 123456 --login
unset VM_ENROLL_FIXTURE
printf '%s\n' '{"user_id":"fixture-owner","address":"fixture@example.invalid","start":"20261201T000000Z","end":"20261231T000000Z","calendars":[{"alias":"default","id":"original","title":"Mine","color":"FF0011"}]}' > "$work/mounts"
mv "$work/calendars.json" "$work/missing"
deny --dav-candidate "$work/dav" "$work/mounts"
[[ ! -e $work/dav/candidate.json ]]
mv "$work/missing" "$work/calendars.json"
silent --dav-candidate "$work/dav" "$work/mounts"
[[ -s $work/dav/candidate.json ]]
echo 'Native enrollment, renewal, access review, DAV and migration fixtures passed.'
