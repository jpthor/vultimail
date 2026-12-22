#!/bin/bash
# For disposable CI hosts only. Exercise the installed service without real mail.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
useradd --create-home box
if [[ $1 == systemd ]]; then
  ./install-ubuntu.sh box
  systemctl is-active vultimail.socket
else
  useradd --create-home protonbridge
  SUDO_USER=box ./install.sh box --owner protonbridge </dev/null
  # No live provider. Check the exact delegated operations on a synthetic configuration.
  setup=/usr/local/bin/vultimail-setup
  delegated() { runuser -u protonbridge -- sudo -n "$setup" "$@"; }
  [[ $(delegated --rw-policy) == '[[], false]' ]]
  if runuser -u protonbridge -- sudo -n /usr/bin/true; then exit 1; fi
  if runuser -u protonbridge -- sudo -n -l "$setup" --merge; then exit 1; fi
  if runuser -u protonbridge -- sudo -n -l "$setup" --activate-lite extra; then exit 1; fi
  [[ $(stat -c %U /var/lib/vultimail-protonlite) == protonbridge ]]
  [[ $(stat -c %U /var/lib/vultimail-simplelogin) == protonbridge ]]
  echo '{"folders":["INBOX"],"blocked_senders":["@example.invalid"]}' >/etc/vultimail/config.json
  chmod 600 /etc/vultimail/config.json
  python3 - <<'PYTEST' | delegated --activate-lite
import json, pwd
print(json.dumps([{"uid": pwd.getpwnam("protonbridge").pw_uid, "token": "a"*64,
                   "services": []}, ["@example.invalid"]]))
PYTEST
  grep -q '"backend": "protonlite"' /etc/vultimail/config.json
  delegated --restore-lite
  grep -q '@example.invalid' /etc/vultimail/config.json
  test ! -e /etc/vultimail/before-protonlite.json
  vultimail-ctl status
fi
python=/opt/vultimail/venv/bin/python
# Use a copy accessible to the unprivileged test account on both runners.
work=$(mktemp -d)
cp -R tests vendor deploy install.sh install-ubuntu.sh vultimail.py lite.py providers.py native.py suite.py simplelogin.py management.py configure.py "$work/"
chmod 755 "$work"
cd "$work"
"$python" -I -c 'import importlib.util; assert importlib.util.find_spec("protonlite") is None; assert importlib.util.find_spec("protonlite_provider.provider") is None'
runuser -u box -- env VULTIMAIL_TEST_LITE_PYTHON=/opt/vultimail/lite-venv/bin/python "$python" -B -m unittest discover -s tests -v
# Tool discovery exercises the installed relay and credential handoff.
echo '{"sha256":"0000000000000000000000000000000000000000000000000000000000000000","folders":["INBOX"]}' >/etc/vultimail/config.json
chmod 600 /etc/vultimail/config.json
vultimail-ctl restart
runuser -u box -- "$python" -I - <<'PY'
import asyncio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def smoke():
    params = StdioServerParameters(command="/usr/local/bin/vultimail-mcp")
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        hello = await session.initialize()
        assert "Bridge CLI" in hello.instructions
        assert "Never open a Proton login page" in hello.instructions
        assert len((await session.list_tools()).tools) == 7

asyncio.run(asyncio.wait_for(smoke(), 30))
PY
# Discover native grants through the same relay, without contacting the owner service.
"$python" -I - <<'PY' >/etc/vultimail/config.json
import json
print(json.dumps({"backend": "protonlite", "protonlite": {
    "uid": 1234, "token": "d" * 64, "services": ["calendar"],
    "folders": ["INBOX", "Trash", "Spam"], "senders": ["bot@example.invalid"],
    "grants": ["content", "empty_trash", "empty_spam", "event_edit", "rsvp"],
}}))
PY
vultimail-ctl restart
runuser -u box -- "$python" -I - <<'PY'
import asyncio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def smoke():
    params = StdioServerParameters(command="/usr/local/bin/vultimail-mcp")
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()
        names = {tool.name for tool in (await session.list_tools()).tools}
        assert {"empty_trash", "empty_spam", "rsvp_event"} <= names
        assert "send_email" not in names

asyncio.run(asyncio.wait_for(smoke(), 30))
PY
vultimail-ctl stop
test ! -S /run/vultimail.sock
