#!/bin/bash
# Exercise MCP framing, policy checks and a mock-linked owner with no live endpoints.
set -euo pipefail
bin=${VULTIMAIL_AUTH_MOCK_BIN:-"$PWD/proton/build/vultimail-auth-mock"}
worker=${VULTIMAIL_BLOOD_BIN:?set VULTIMAIL_BLOOD_BIN}
[[ $EUID != 0 && $bin == /*/vultimail-auth-mock && -x $bin && ! -L $bin && -x $worker ]]
umask 077
d=$(mktemp -d /tmp/vm-mcp.XXXXXXXX)
pid=
cleanup() {
    if [[ $pid ]]; then kill "$pid" 2>/dev/null || true; wait "$pid" || true; fi
    rm -rf -- "$d"
}
trap cleanup EXIT
token=$(printf 'a%.0s' {1..64})
fp=$(printf 'A%.0s' {1..40})
printf '{"backend":"protonlite","protonlite":{"uid":%s,"token":"%s","services":[]}}' "$(id -u)" "$token" >"$d/config.json"
printf '{"fingerprint":"%s","token":"%s","user_id":"fixture-owner","address":"fixture@example.invalid","mail":true,"blocked_senders":[]}' "$fp" "$token" >"$d/policy.json"
echo '{"version":1,"uid":"fixture-uid","username":"fixture@example.invalid","access_token":"fixture-access","refresh_token":"fixture-refresh","salted_key_pass":""}' >"$d/protonlite-session.$fp.gpg"
echo '{"Code":1000,"User":{"ID":"fixture-owner"}}' >"$d/users.json"
echo '{"Code":1000,"Addresses":[{"Email":"fixture@example.invalid","Status":1,"ID":"fixture-address"}]}' >"$d/addresses.json"
echo '{"Code":1000,"Messages":[{"ID":"m1","Sender":{"Address":"fixture@example.invalid"},"Time":1735689600,"Subject":"Synthetic message","Unread":1,"LabelIDs":["0"]}]}' >"$d/messages.json"
env -i PATH="" VULTIMAIL_AUTH_DIR="$d" VULTIMAIL_MOCK_DIR="$d" "$bin" </dev/null &
pid=$!
for i in {1..500}; do [[ -S $d/socket ]] && break; kill -0 "$pid"; sleep .01; done
[[ -S $d/socket ]]
env -i PATH="" CREDENTIALS_DIRECTORY="$d" VULTIMAIL_TEST_SOCKET="$d/socket" "$worker" >"$d/replies" <<'REQUESTS'
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"list_unread_emails","arguments":{}}}
{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"manage_drive_acl","arguments":{"destination":"Team","email":"fixture@example.invalid","action":"revoke"}}}
REQUESTS
[[ $(wc -l <"$d/replies") == 4 ]]
sed -n '2p' "$d/replies" | grep -q list_unread_emails
if sed -n '2p' "$d/replies" | grep -Eq '"(manage_drive_acl|read_email|send_email)"'; then exit 1; fi
sed -n '3p' "$d/replies" | grep -q 'Synthetic message'
sed -n '4p' "$d/replies" | grep -Eq '"error":|"isError":true'
if grep -Eq "$token|fixture-(uid|access|refresh)" "$d/replies"; then exit 1; fi
echo 'Synthetic worker and owner checks passed.'
