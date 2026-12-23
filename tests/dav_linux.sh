#!/bin/bash
# Disposable CI only. No live accounts, Tailscale, or public listeners.
set -euo pipefail
base=/opt/vultimail
cfg=/etc/vultimail/config.json
test -x /usr/local/bin/vultimail-dav
vultimail-setup --dav --help | grep -q -- '--funnel'
if runuser -u box -- vultimail-setup --dav --private --no-pair; then exit 1; fi
test ! -e "$cfg"
if vultimail-setup --dav --funnel --no-pair; then exit 1; fi
test ! -e /etc/vultimail/dav.json
cat >"$cfg" <<'JSON'
{"backend":"protonlite","protonlite":{"token":"fixture","services":["contacts"],"grants":["contact_create","contact_edit","contact_details"]},"simplelogin":{"token":"fixture"}}
JSON
chmod 600 "$cfg"
before=$(sha256sum "$cfg")
./install.sh box --dav-only
[[ $(sha256sum "$cfg") == "$before" ]]
# Install the isolated DAV environment and exercise both managed transports
# with the real unprivileged worker, replacing only the relay in the CI copy.
cat >"$base/dav-fixture" <<'PY'
#!/usr/bin/python3
import json,os,sys
assert os.getuid() != 0
for line in sys.stdin:
    req=json.loads(line)
    if "id" not in req: continue
    if req["method"]=="initialize":
        data=dict(protocolVersion="2025-06-18", serverInfo=dict(name="fixture",version="1"), capabilities=dict(tools={}))
    elif req["method"]=="tools/list":
        data=dict(tools=[dict(name=n,inputSchema=dict(type="object")) for n in ("capabilities","list_contact_records","read_contact","save_contact")])
    elif req["method"]=="tools/call" and req["params"]["name"]=="list_contact_records":
        assert req["params"]["arguments"]==dict(page=0)
        data=dict(content=[], structuredContent=dict(items=[], total=0, more=False))
    else:
        assert req["params"]["name"]=="capabilities"
        assert req["params"]["arguments"]==dict(check_services=True)
        data=dict(content=[], structuredContent=dict(backend="protonlite",read_only=False,status=dict(contacts="connected"),grants=["contact_create","contact_edit","contact_details"]))
    print(json.dumps(dict(jsonrpc="2.0",id=req["id"],result=data)),flush=True)
PY
chmod 755 "$base/dav-fixture"
sed -i 's|/usr/local/bin/vultimail-mcp|/opt/vultimail/dav-fixture|g' "$base/vultimail_dav.py"
python3 -I - <<'PY'
import json,os,sys
sys.path.insert(0,"/opt/vultimail")
import dav_setup as d
d.dependencies()
d.RUNTIME.mkdir(mode=0o700,exist_ok=True)
for funnel in (False,True):
    cfg=dict(account=d.account(), uid=d.bot().pw_uid, username="test", funnel=funnel, url="https://test.invalid")
    d.CONFIG.write_text(json.dumps(cfg))
    d.start()
    try:
        d.ready(cfg,False,20)
        assert d.probe(unix=funnel,path="/.well-known/carddav")
    finally:
        # Only the local listener was started. No public route to remove.
        d.stop(dict(cfg,funnel=False))
        d.CONFIG.unlink()
PY
[[ $(sha256sum "$cfg") == "$before" ]]
rm "$cfg" "$base/dav-fixture"
./install.sh box --dav-only
