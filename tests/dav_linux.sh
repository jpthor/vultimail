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
{"backend":"protonlite","protonlite":{"token":"fixture","services":["contacts","calendar"],"grants":["contact_create","contact_edit","contact_details","event_create","event_edit"]},"simplelogin":{"token":"fixture"}}
JSON
chmod 600 "$cfg"
before=$(sha256sum "$cfg")
# Verify the release connector upgrade on a fresh installation, including drift detection.
stage=$(mktemp -d)
mkdir "$stage/connector"
cp deploy/vultidav/update-connector.sh "$stage/"
cp providers.py deploy/{protonlite_service,dav_invitations}.py "$stage/connector/"
"$stage/update-connector.sh"
cmp "$base/dav_invitations.py" deploy/dav_invitations.py
echo '# local edit' >> "$base/dav_invitations.py"
if "$stage/update-connector.sh"; then exit 1; fi
grep -q '^# local edit' "$base/dav_invitations.py"
./install-legacy.sh box --calendar-refresh
vultimail-dav --help | grep -q -- '--device-calendars'
cmp deploy/calendar_invites.py "$base/calendar_invites.py"
cmp deploy/owner.py "$base/owner.py"
cmp deploy/protonlite_service.py "$base/protonlite_service.py"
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
        data=dict(tools=[dict(name=n,inputSchema=dict(type="object")) for n in ("capabilities","list_contact_records","read_contact","save_contact","list_calendars","list_events","read_event","save_event","update_event")])
    elif req["method"]=="tools/call" and req["params"]["name"]=="list_contact_records":
        assert req["params"]["arguments"]==dict(page=0)
        data=dict(content=[], structuredContent=dict(items=[], total=0, more=False))
    elif req["method"]=="tools/call" and req["params"]["name"]=="list_calendars":
        data=dict(content=[],structuredContent=dict(connected=True,calendars=["default","calendar-7"],identities={"default":"a"*64,"calendar-7":"b"*64}))
    elif req["method"]=="tools/call" and req["params"]["name"]=="list_events":
        assert req["params"]["arguments"]["calendar"] in ("default","calendar-7")
        assert req["params"]["arguments"]["calendar_identity"] in ("a"*64,"b"*64)
        data=dict(content=[], structuredContent=dict(items=[],more=False))
    else:
        assert req["params"]["name"]=="capabilities"
        assert req["params"]["arguments"]==dict(check_services=True)
        data=dict(content=[], structuredContent=dict(backend="protonlite",read_only=False,status=dict(contacts="connected",calendar="connected"),grants=["contact_create","contact_edit","contact_details","event_create","event_edit"]))
    print(json.dumps(dict(jsonrpc="2.0",id=req["id"],result=data)),flush=True)
PY
chmod 755 "$base/dav-fixture"
sed -i 's|/usr/local/bin/vultimail-mcp|/opt/vultimail/dav-fixture|g' "$base/vultimail_dav.py"
python3 -I - <<'PY'
import json,os,sys
sys.path.insert(0,"/opt/vultimail")
import dav_setup as d
import base64,http.client,subprocess,uuid

def pair(cfg,calendar,label=None):
    argv,opts=d.worker(cfg,*d.pair_command(cfg,label or uuid.uuid4().hex,True,calendar))
    return subprocess.check_output(argv,**opts).strip()

def discover(password,calendar,shared=False):
    conn=http.client.HTTPConnection("127.0.0.1",5232,timeout=10)
    auth=base64.b64encode(b"test:"+password).decode()
    conn.request("PROPFIND","/vulti/",headers={"Depth":"1","Authorization":"Basic "+auth})
    response=conn.getresponse()
    body=response.read()
    conn.close()
    assert response.status==207 and b"/vulti/contacts/" in body
    assert (b"/vulti/default/" in body)==calendar
    assert (b"/vulti/calendar-7/" in body)==shared
    assert (b"Shared calendar" in body)==shared

d.dependencies()
d.RUNTIME.mkdir(mode=0o700,exist_ok=True)
for funnel in (False,True):
    cfg=dict(account=d.account(), uid=d.bot().pw_uid, username="test", funnel=funnel, url="https://test.invalid")
    if not funnel:
        label=uuid.uuid4().hex
        old=pair(cfg,False,label)
        cfg["calendar"]=True
        original=pair(cfg,True)
        cfg["profiles"]=d.calendar_profiles([["default","273EB2","Primary"],["calendar-7","8080FF","Shared calendar"]])
    d.CONFIG.write_text(json.dumps(cfg))
    d.start()
    try:
        d.ready(cfg,False,20)
        assert b"contacts" in subprocess.check_output([d.CLI, "--health"])
        assert d.probe(unix=funnel,path="/.well-known/carddav")
        if not funnel:
            discover(old,False)
            # Only bypass external HTTPS checks on this disposable local fixture.
            real_ready=d.ready
            d.ready=lambda *a: None
            sys.argv=["vultimail-dav","--device-calendars",label]
            d.main()
            discover(old,True,True)
            sys.argv=["vultimail-dav","--device-contacts-only",label]
            d.main()
            discover(old,False)
            d.ready=real_ready
            discover(original,True)
            discover(pair(cfg,True),True,True)
    finally:
        # Only the local listener was started. No public route to remove.
        d.stop(dict(cfg,funnel=False))
        d.CONFIG.unlink()
PY
[[ $(sha256sum "$cfg") == "$before" ]]
rm "$cfg" "$base/dav-fixture"
./install-legacy.sh box --dav-only
