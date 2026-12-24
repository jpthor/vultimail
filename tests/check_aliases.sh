#!/bin/bash
# Synthetic one-shot requests. Only the test executable accepts scripted replies.
set -euo pipefail
cd "$(dirname "$0")/.."
bin=proton/build/vultimail-aliases-mock
dir=$(mktemp -d)
trap 'rm -rf "$dir"' EXIT
export CREDENTIALS_DIRECTORY="$dir"
token=$(printf '%064d' 0)
policy() {
    printf '{"key":"synthetic-key-123","token":"%s","write":%s,"forwarding":%s,"delete":%s}' "$token" "$1" "$2" "$3" > "$dir/simplelogin.json"
}
expect() {
    local result
    result=$(printf '{"token":"%s","name":"%s","args":%s}\n' "$token" "$1" "$2" |
        REPLY0="${4:-}" REPLY1="${5:-}" REPLY2="${6:-}" "$bin")
    if [[ "$result" != "$3" ]]; then echo "Unexpected result for $1: $result" >&2; exit 1; fi
}
inventory='GET v2/mailboxes |{"mailboxes":[{"id":5,"verified":true,"default":true}]}'
custom='POST v3/alias/custom/new {"alias_prefix":"x","signed_suffix":"s","mailbox_ids":[5],"note":""}|{"id":7}'
args='{"prefix":"x","signed_suffix":"s","mailbox_ids":[5]}'
policy false false false
expect simplelogin_stats '{}' '{"nb_alias":1,"nb_forward":2,"nb_block":3,"nb_reply":4}' 'GET stats |{"nb_alias":1,"nb_forward":2,"nb_block":3,"nb_reply":4,"private":"x"}'
expect list_aliases '{}' '{"aliases":[]}' 'GET v2/aliases?page_id=0 |{"aliases":[]}'
expect list_aliases '{"query":"x","page":8}' '{"aliases":[]}' 'POST v2/aliases?page_id=8 {"query":"x"}|{"aliases":[]}'
expect alias_options '{}' '{"can_create":true,"suffixes":[]}' 'GET v5/alias/options |{"can_create":true,"suffixes":[]}'
expect list_forwarding_mailboxes '{}' '{"mailboxes":[{"id":5,"verified":true,"default":true}]}' "$inventory"
expect list_reverse_aliases '{"alias_id":7}' '{"contacts":[]}' 'GET aliases/7/contacts?page_id=0 |{"contacts":[]}'
expect create_random_alias '{}' null 'POST alias/random/new {"note":""}|{"id":7}'
policy true false false
expect create_random_alias '{}' '{"id":7}' 'POST alias/random/new {"note":""}|{"id":7}'
expect create_custom_alias "$args" '{"id":7}' "$inventory" "$custom"
expect create_custom_alias "$args" null "${inventory/true\}/false\}}" "$custom"
expect set_alias_enabled '{"alias_id":7,"enabled":true}' '{"id":7,"enabled":true}' 'GET aliases/7 |{"enabled":false}' 'POST aliases/7/toggle |{"enabled":true}'
expect create_reverse_alias '{"alias_id":7,"contact":"a@x"}' '{"id":1}' 'POST aliases/7/contacts {"contact":"a@x"}|{"id":1}'
policy false true true
expect add_forwarding_mailbox '{"email":"a@x"}' '{"id":1}' 'POST mailboxes {"email":"a@x"}|{"id":1}'
expect set_alias_mailboxes '{"alias_id":7,"mailbox_ids":[5]}' '{"id":7}' "$inventory" 'PATCH aliases/7 {"mailbox_ids":[5]}|{}' 'GET aliases/7 |{"id":7}'
expect set_default_forwarding_mailbox '{"mailbox_id":5}' '{"id":5,"default":true}' "$inventory" 'PUT mailboxes/5 {"default":true}|{}'
expect delete_alias '{"alias_id":7,"confirm_email":"a@x"}' '{"id":7,"deleted":true}' 'GET aliases/7 |{"email":"a@x"}' 'DELETE aliases/7 |{"deleted":true}'
expect delete_alias '{"alias_id":7,"confirm_email":"a@x"}' null 'GET aliases/7 |{"email":"b@x"}' 'DELETE aliases/7 |{"deleted":true}'
expect list_aliases '{}' null 'GET v2/aliases?page_id=0 |{"aliases":[{"name":"s\u0079nthetic-key-123"}]}'
expect list_aliases '{"page":true}' null
expect list_aliases '{"page":0,"page":1}' null
expect read_email '{}' null
token=$(printf '%064d' 1)
expect list_aliases '{}' null 'GET v2/aliases?page_id=0 |{"aliases":[]}'
echo "SimpleLogin mock checks passed"
