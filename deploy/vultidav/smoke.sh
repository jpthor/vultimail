#!/usr/bin/env bash
# Offline Linux artifact check. No live account, config or session is used.
set -euo pipefail
cd "$(dirname "$0")/../.."
(cd dist && sha256sum -c vultidav-linux-x86_64.sha256)
tmp=$(mktemp -d)
export HOME=$tmp
trap 'if [[ -n ${pid:-} ]]; then kill "$pid" 2>/dev/null || :; fi; rm -rf "$tmp"' EXIT
bin=(dist/vultidav-linux-x86_64 --config deploy/vultidav/example.toml --state "$tmp/state")
"${bin[@]}" check
"${bin[@]}" serve &
pid=$!
for i in {1..60}; do
    if curl -so /dev/null http://127.0.0.1:5232/; then break; fi
    kill -0 "$pid"
    sleep 1
done
for path in carddav caldav; do
    [[ $(curl -H 'Host: dav.example.org' -sS -o /dev/null -w '%{http_code}' "http://127.0.0.1:5232/.well-known/$path") == 401 ]]
done
kill -0 "$pid"
curl -fsS -H 'Host: auth.example.org' http://127.0.0.1:5232/ | grep -q 'Connect your phone'
[[ $(curl -sS -o /dev/null -w '%{http_code}' -H 'Host: auth.example.org' http://127.0.0.1:5232/.well-known/caldav) == 404 ]]
