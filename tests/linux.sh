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
  install -d -m 0700 /etc/vultimail
  echo '{"sha256":"test","folders":["INBOX"],"blocked_senders":["@example.invalid"]}' >/etc/vultimail/config.json
  SUDO_USER=box ./install.sh box --owner protonbridge </dev/null
  # No live provider. Check the exact delegated operations on a synthetic configuration.
  setup=/usr/local/bin/vultimail-setup
  delegated() { runuser -u protonbridge -- sudo -n "$setup" "$@"; }
  [[ $(delegated --policy) == '["@example.invalid"]' ]]
  if runuser -u protonbridge -- sudo -n /usr/bin/true; then exit 1; fi
  if runuser -u protonbridge -- sudo -n -l "$setup" --merge; then exit 1; fi
  if runuser -u protonbridge -- sudo -n -l "$setup" --activate-lite extra; then exit 1; fi
  [[ $(stat -c %U /var/lib/vultimail-protonlite) == protonbridge ]]
  [[ $(stat -c %U /var/lib/vultimail-simplelogin) == protonbridge ]]
  python3 - <<'PYTEST' | delegated --activate-lite
import json, pwd
print(json.dumps([{"uid": pwd.getpwnam("protonbridge").pw_uid, "token": "a"*64,
                   "services": []}, ["@example.invalid"]]))
PYTEST
  grep -q '"backend": "protonlite"' /etc/vultimail/config.json
  delegated --reset-lite
  test ! -e /etc/vultimail/config.json
  grep -q '@example.invalid' /etc/vultimail/retired-config.json
  vultimail-ctl status
  # Verify that the service key and owner listener work without any TTY.
  install -d -m 0700 -o box /home/box/.config/vultimail
  install -m 0700 -o box tests/deny_agent.py /home/box/vulti-agent
  profile=/home/box/.config/vultimail/agent.json
  cat > "$profile" <<'PROFILE'
{"bot":"box","username":"fixture@example.invalid","access":"metadata","senders":[],"contacts":false,
"drive":"","calendars":[],"totp":false,"vulti":{"command":"/home/box/vulti-agent",
"proton":{"id":"fixture","site":"proton.me","username":"fixture@example.invalid"}}}
PROFILE
  chmod 600 "$profile"
  chown box "$profile"
  vultimail-arm --approve --service-key < "$profile"
  if result=$(runuser -u box -- vultimail-connect 2>&1); then exit 1; fi
  [[ $result == *"Enrollment did not complete"* && $result != *synthetic-private* ]]
  test -f /home/box/vulti-called
  test ! -e /etc/vultimail/config.json
  mv "$profile" "$profile.tested"
  runuser -u protonbridge -- /opt/vultimail/venv/bin/python -I -B - <tests/enroll_linux.py
  if result=$(runuser -u box -- vultimail-connect 2>&1); then exit 1; fi
  [[ $result == *"Enrollment did not complete"* && $result != *synthetic-private* ]]
  if runuser -u box -- vultimail-connect; then exit 1; fi
  [[ $(cat /home/protonbridge/.config/vultimail/calls) == invoked ]]
  test ! -e /etc/vultimail/config.json
fi
python=/opt/vultimail/venv/bin/python
# Use a copy accessible to the unprivileged test account on both runners.
work=$(mktemp -d)
cp -R tests vendor deploy install.sh install-ubuntu.sh vultimail.py lite.py providers.py native.py suite.py simplelogin.py "$work/"
chmod 755 "$work"
cd "$work"
"$python" -I -c 'import importlib.util; assert importlib.util.find_spec("protonlite") is None; assert importlib.util.find_spec("protonlite_provider.provider") is None'
runuser -u box -- env VULTIMAIL_TEST_LITE_PYTHON=/opt/vultimail/lite-venv/bin/python "$python" -B -m unittest discover -s tests -v
# Discover native grants through the same relay, without contacting the owner service.
"$python" -I - <<'PY' >/etc/vultimail/config.json
import json
print(json.dumps({"backend": "protonlite", "protonlite": {
    "uid": 1234, "token": "d" * 64, "services": ["calendar"],
    "folders": ["INBOX", "Trash", "Spam"], "senders": ["bot@example.invalid"],
    "grants": ["content", "empty_trash", "empty_spam", "event_edit", "rsvp"],
}}))
PY
chmod 600 /etc/vultimail/config.json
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
