#!/bin/bash
# Offline only. Run in a new disposable container using the companion Dockerfile.
# docker run --init --rm --network=none -v "$PWD/vultimail-native:/suite:ro" \
#   -v "$PWD/tests:/tests:ro" vm-tini bash /tests/native_container_linux.sh --disposable-container /suite
set -euo pipefail
[[ ${1:-} == --disposable-container && $EUID == 0 && ! -e /run/systemd/system ]] || exit 2
[[ $(ls /sys/class/net) == lo && -e /.dockerenv ]] || exit 2
for path in /etc/vultimail{,-native} /opt/vultimail{,-native} /usr/local/bin/vultimail-mcp \
            /run/vultimail.sock /var/lib/vultimail-{protonlite,simplelogin}; do
    [[ ! -e $path && ! -L $path ]] || exit 2
done
cd "${2:?missing package directory}"
sha256sum --quiet -c SHA256SUMS
trap 'echo "Container fixture failed at line $LINENO" >&2' ERR
umask 022
groupadd --system vultimail-clients
useradd --create-home --groups vultimail-clients fixturebot
useradd --create-home fixtureowner
groupadd --system --gid 993 vultimail
useradd --system --uid 997 --gid vultimail --shell /usr/sbin/nologin vultimail
uid=$(id -u fixtureowner)
home=/home/fixtureowner
relay=/usr/local/bin/vultimail-mcp
socket=/run/vultimail.sock
alias_socket=/var/lib/vultimail-simplelogin/adapter.sock
old=/etc/vultimail/config.json
new=/etc/vultimail-native/config.json
admin=/opt/vultimail-native/install
bin=/opt/vultimail-native/libexec
server=$bin/vultimail-container
install -d -m700 /etc/vultimail
install -d -m711 -o fixtureowner /var/lib/vultimail-{protonlite,simplelogin}
install -d -m700 -o fixtureowner "$home/auth" "$home/.config/vultimail-aliases"
printf '%s\n' '#!/bin/sh' 'exec /usr/bin/socat STDIO UNIX-CONNECT:/run/vultimail.sock' > "$relay"
chmod 755 "$relay"
umask 077
d=$(mktemp -d)
jq -n --argjson uid "$uid" '{
    backend:"protonlite",
    protonlite:{uid:$uid,token:("a"*64),services:["calendar","contacts","drive"],
        folders:["INBOX","Archive","Spam","Trash","Sent","Drafts"],
        senders:["fixture@example.invalid","second@example.invalid","third@example.invalid"],
        grants:["attachments","calendar_admin","contact_create","contact_details","contact_edit",
          "content","download","draft","empty_spam","empty_trash","event_create","event_edit",
          "file_edit","filters","folders","groups","organize","rsvp","schedule","send","tree",
          "tree_write","upload"],event_delete:true},
    simplelogin:{token:("b"*64),write:true,delete:false,forwarding:false}
}' >"$old"
sha256sum "$old" "$relay" >"$d/before"
umask 022

deny() {
    local code=0
    timeout 5 "$@" >/dev/null 2>&1 || code=$?
    [[ $code == 1 || $code == 2 ]]
}
await_socket() {
    for _ in {1..250}; do
        if [[ -S $1 ]]; then
            # Wait for publication after the root-only bind.
            if [[ $1 == "$socket" && $(stat -c '%a:%U:%G' "$1") == 660:root:vultimail-clients ]]; then return; fi
            if [[ $1 == "$alias_socket" && $(stat -c '%a:%U' "$1") == 666:fixtureowner ]]; then return; fi
        fi
        kill -0 "$2"
        sleep .02
    done
    return 1
}
# A local echo fixture represents the old listener. No Python, account, or network.
legacy() {
    socat UNIX-LISTEN:"$socket",mode=0660,group=vultimail-clients,fork EXEC:/bin/cat &
    legacy_pid=$!
    await_socket "$socket" "$legacy_pid"
    [[ $(echo legacy | timeout 5 runuser -u fixturebot -- "$relay") == legacy ]]
}
stop_legacy() {
    kill "$legacy_pid"
    wait "$legacy_pid" || [[ $? == 143 ]]
    [[ ! -e $socket ]]
}

legacy
deny ./install fixturebot --owner fixtureowner --migrate
./install fixturebot --owner fixtureowner --migrate-container
deny ./install fixturebot --owner fixtureowner --migrate-container
sha256sum --quiet -c "$d/before"
[[ ! -e $new && ! -e /etc/systemd/system/vultimail-native.socket && ! -e /etc/systemd/user/vultimail-auth.service ]]
[[ $(id -u vultimail-native-worker) != "$(id -u vultimail)" ]]
deny "$admin" --switch-container
umask 077
"$admin" --export-policy >"$d/export"
jq -e --slurpfile orig "$old" '
    . == ($orig[0] | del(.simplelogin) | .protonlite.token = ("0"*64))
' "$d/export" >/dev/null
# Exercise the real native offline owner migration. Never run --login or load a session.
jq -n --argjson worker "$(id -u vultimail-native-worker)" '{
    fingerprint:("F"*40),user_id:"fixture-owner",address:"fixture@example.invalid",
    blocked_senders:["@blocked.invalid"],mail:true,worker_uid:$worker,
    grants:["content","organize","folders","draft","send","schedule","attachments",
            "filters","empty_spam","empty_trash"],
    contacts:true,worker_contacts:true,contact_grants:["contact_details","contact_create","contact_edit","groups"],
    calendar_id:"fixture-calendar",calendars:{"calendar-2":"fixture-shared"},
    worker_calendar:true,worker_calendar_admin:true,worker_rsvp:true,
    worker_event_create:true,worker_event_edit:true,worker_event_delete:true,
    drive_root:"Fixture",drive_grants:["tree","download","upload","file_edit","tree_write"]
}' >"$d/profile"
install -m600 -o fixtureowner "$d/profile" "$home/profile"
install -m600 -o fixtureowner "$d/export" "$home/export"
runuser -u fixtureowner -- env VULTIMAIL_AUTH_DIR="$home/auth" "$bin/vultimail-auth" --migrate "$home/profile" "$home/export"
worker=$home/auth/worker.json
jq -e '.calendar_id=="fixture-calendar" and .calendars=={"calendar-2":"fixture-shared"}
       and .blocked_senders==["@blocked.invalid"] and .drive_root=="Fixture"
       and .worker_event_delete==true' "$home/auth/policy.json" >/dev/null
jq -e '.protonlite | (has("calendar_id") or has("calendars") or has("blocked_senders")) | not' "$worker" >/dev/null
for edit in '.protonlite.token=("a"*64)' 'del(.protonlite.grants[0])' '.protonlite.grants[0]=.protonlite.grants[1]' \
            '.protonlite.grants[0]="shares"' '.protonlite.senders[0]="extra@example.invalid"' \
            '.protonlite.event_delete=false' '.protonlite.folders=["INBOX"]'; do
    jq "$edit" "$worker" >"$d/bad"
    deny "$admin" --configure <"$d/bad"
    [[ ! -e $new ]]
done
"$admin" --configure <"$worker"
deny "$admin" --check-container
jq '.simplelogin | .token=("c"*64)' "$old" >"$d/alias"
for edit in '.token=("b"*64)' '.forwarding=true' '.delete=true' '.write=false'; do
    jq "$edit" "$d/alias" >"$d/bad"
    deny "$admin" --attach-simplelogin <"$d/bad"
done
"$admin" --attach-simplelogin <"$d/alias"
"$admin" --check-container
stop_legacy
deny "$admin" --switch-container
"$admin" --commit-access
deny "$server" --worker
[[ ! -e $socket ]]
staged=/opt/vultimail-native/relays/native
cp -p "$staged" "$d/native"
printf 'X' | dd of="$staged" bs=1 count=1 conv=notrunc status=none
deny "$admin" --switch-container
cp -p "$d/native" "$staged"
legacy
deny "$admin" --switch-container
stop_legacy
sha256sum --quiet -c "$d/before"
"$admin" --check-container
"$admin" --switch-container
cmp vultimail-mcp "$relay"
[[ $(stat -c '%a:%U' "$new") == 600:root ]]
deny runuser -u fixturebot -- test -r "$new"
deny runuser -u vultimail-native-worker -- test -r "$new"

# Alias supervisor on a private fixture. An invalid token must fail before HTTP.
jq '.key="offline-fixture"' "$d/alias" >"$d/alias-owner"
install -m600 -o fixtureowner "$d/alias-owner" "$home/.config/vultimail-aliases/simplelogin.json"
setpriv --reuid=fixtureowner --regid=fixtureowner --init-groups env HOME="$home" "$server" --aliases &
alias_pid=$!
await_socket "$alias_socket" "$alias_pid"
[[ $(echo '{}' | timeout 5 runuser -u vultimail-native-worker -- socat STDIO UNIX-CONNECT:"$alias_socket") == null ]]
kill "$alias_pid"
wait "$alias_pid"
[[ ! -e $alias_socket ]]

"$server" --worker &
pid=$!
await_socket "$socket" "$pid"
[[ $(stat -c '%a:%U:%G' "$socket") == 660:root:vultimail-clients ]]
deny "$server" --worker
deny "$admin" --restore-container
deny flock -n -x /etc/vultimail-native true
deny runuser -u fixtureowner -- "$relay" </dev/null
timeout 15 runuser -u fixturebot -- "$relay" >"$d/rpc" <<'RPC'
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"capabilities","arguments":{"check_services":true}}}
RPC
# Absent adapters must report unavailable. This fixture never connects to live services.
jq -es --slurpfile old "$old" '
    $old[0].protonlite as $p | .[1].result.tools as $tools |
    .[2].result.structuredContent as $c | $c.service_permissions as $s |
    map(.id)==[1,2,3] and .[0].result.serverInfo.name=="VultiMail" and
    (.[1].result.nextCursor==null) and ($tools|length)==94 and
    ($tools|map(.name)|unique|length)==($tools|length) and
    all($tools[]; .inputSchema.type=="object") and
    ($tools|map(.name)|index("manage_drive_acl")==null and index("send_email")!=null) and
    $c.backend=="protonlite" and $c.read_only==false and
    ($c.grants|length)==23 and ($c.grants|sort)==($p.grants|sort) and
    ($c.folders|sort)==($p.folders|sort) and ($c.from_addresses|sort)==($p.senders|sort) and
    ($c.services|sort)==["calendar","contacts","drive","simplelogin"] and
    all($s.calendar,$s.contacts,$s.drive; .write==true and .delete==true) and
    ($s.calendar.invitation_actions|length)==4 and $s.simplelogin==($old[0].simplelogin|del(.token)) and
    ($c.status|length)==4 and all($c.status[]; .=="unavailable")
' "$d/rpc" >/dev/null
jq -r '.protonlite.token,.simplelogin.token' "$new" >"$d/tokens"
if grep -Fq -f "$d/tokens" "$d/rpc"; then exit 1; else [[ $? == 1 ]]; fi
kill "$pid"
wait "$pid"
[[ ! -e $socket ]]
# Keep rollback available even if the staged binary is later damaged.
printf 'X' | dd of="$staged" bs=1 count=1 conv=notrunc status=none
"$admin" --restore-container
sha256sum --quiet -c "$d/before"
deny "$server" --worker
[[ ! -e $socket ]]
legacy
stop_legacy
echo 'Container migration, exact 23 grants, offline MCP, alias rejection and legacy rollback passed.'
