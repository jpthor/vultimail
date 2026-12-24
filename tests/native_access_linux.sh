#!/bin/bash
# Only after native_install_linux.sh in an empty disposable systemd guest.
set -euo pipefail
[[ ${1:-} == --disposable-guest && $EUID == 0 && ! -e /etc/vultimail/config.json ]] || exit 2
base=/opt/vultimail-native
uid=$(id -u vmtestowner)
[[ $(cat "$base/installation") == "$uid vultimail" ]] || exit 2
admin="$base/install"
config=/etc/vultimail/config.json
token=$(printf 'a%.0s' {1..64})
alias_token=$(printf 'b%.0s' {1..64})
handoff() {
    printf '{"backend":"protonlite","protonlite":{"uid":%s,"token":"%s","services":[],"grants":%s,"senders":%s}%s}\n' "$uid" "$token" "$1" "$2" "${3:-}"
}
deny() {
    if "$admin" "$1"; then exit 1; fi
}
sl="{\"token\":\"$alias_token\",\"write\":true}"
handoff '["content"]' '[]' ",\"simplelogin\":{\"token\":\"$token\"}" | deny --configure
handoff '["content"]' '[]' ",\"simplelogin\":$sl" | "$admin" --configure
original=$(sha256sum "$config")
handoff '["content","send"]' '["one@example.invalid"]' | deny --refresh-senders
handoff '["content"]' '["one@example.invalid"]' | "$admin" --refresh-senders
grep -q 'one@example.invalid' "$config"
grep -q "$alias_token" "$config"
cp -p "$config" "$config.reviewed"
sed -i 's/one@example.invalid/stale@example.invalid/' "$config"
deny --rollback-access
deny --commit-access
grep -q 'stale@example.invalid' "$config"
mv "$config.reviewed" "$config"
"$admin" --rollback-access
[[ $(sha256sum "$config") == "$original" ]]
# Interrupt between staging and publishing, then recover without replacing a third policy.
handoff '["content"]' '["two@example.invalid"]' | "$admin" --refresh-senders
mv "$config" "$config.proposed"
umask 077
tail -n +2 "$config.previous" > "$config"
deny --commit-access
"$admin" --rollback-access
[[ ! -e $config.proposed && $(sha256sum "$config") == "$original" ]]
handoff '["content","filters"]' '[]' | "$admin" --enable-filters
"$admin" --commit-access
grep -q '"filters"' "$config"
printf '%s\n' "$sl" | deny --attach-simplelogin
# Check worker discovery with the synthetic token and an owner-UID fixture socket.
# The disposable user may access only the mock endpoint and the public response.
d=$(mktemp -d /tmp/vm-alias-test.XXXXXXXX)
chmod 711 "$d"
install -d -m700 -o vmtestowner "$d/peer"
install -m600 "$config" "$d/peer/config.json"
cat >"$d/check" <<'SCRIPT'
#!/bin/bash
read -r request
[[ $request == *'"name":"simplelogin_stats"'* && $request == *"$(printf 'b%.0s' {1..64})"* ]] || exit 1
printf '{"aliases":1}\n'
SCRIPT
chmod 755 "$d/check"
runuser -u vmtestowner -- socat "UNIX-LISTEN:$d/peer/sl_socket" "EXEC:$d/check" &
peer=$!
for i in {1..100}; do [[ -S $d/peer/sl_socket ]] && break; sleep .02; done
[[ -S $d/peer/sl_socket ]]
env -i CREDENTIALS_DIRECTORY="$d/peer" VULTIMAIL_TEST_SOCKET="$d/peer/socket" VULTIMAIL_TEST_SL_SOCKET="$d/peer/sl_socket" "$base/libexec/vultimail-blood" > "$d/report" <<'MCP'
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"capabilities","arguments":{"check_services":true}}}
MCP
grep -Fq '"simplelogin":"connected"' "$d/report"
wait "$peer"
if grep -q "$alias_token" "$d/report"; then exit 1; fi
echo 'Synthetic fresh alias configuration, reviewed permissions, rollback and capabilities passed.'
