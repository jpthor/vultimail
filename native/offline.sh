#!/bin/bash
# Synthetic stdio only. No relay, service manager, live Unix sockets or login.
set -euo pipefail
[[ $# == 0 && $EUID != 0 ]] || exit 2
export PATH=/usr/bin:/bin
cd "$(dirname "$0")"
sha256sum --quiet -c SHA256SUMS
umask 077
d=$(mktemp -d /tmp/vm-stdio.XXXXXXXX)
trap 'rm -rf -- "$d"' EXIT
old=$d/config.json
uid=$(id -u)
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
timeout 15 env -i CREDENTIALS_DIRECTORY="$d" VULTIMAIL_TEST_SOCKET="$d/socket" \
    VULTIMAIL_TEST_SL_SOCKET="$d/sl_socket" ./libexec/vultimail-blood >"$d/rpc" <<'RPC'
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
jq -r '.protonlite.token,.simplelogin.token' "$old" >"$d/tokens"
if grep -Fq -f "$d/tokens" "$d/rpc"; then exit 1; else [[ $? == 1 ]]; fi
echo 'Offline stdio passed with 94 distinct object schemas, 23 synthetic grants, three senders, six folders and four invitation actions. All adapter endpoints were isolated and unavailable.'
