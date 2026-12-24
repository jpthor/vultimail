#!/bin/bash
# For disposable CI hosts only. Exercise the installed service without real mail.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
useradd --create-home box
if [[ $1 == systemd ]]; then
  ./install-legacy.sh box
  systemctl is-active vultimail.socket
else
  useradd --create-home protonbridge
  install -d -m 0700 /etc/vultimail
  echo '{"sha256":"test","folders":["INBOX"],"blocked_senders":["@example.invalid"]}' >/etc/vultimail/config.json
  SUDO_USER=box ./install-legacy.sh box --owner protonbridge </dev/null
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
                   "services": [], "grants": ["send"], "senders": ["old@example.invalid"]}, ["@example.invalid"]]))
PYTEST
  grep -q '"backend": "protonlite"' /etc/vultimail/config.json
  python3 - <<'PYTEST' | delegated --save-senders
import json
with open("/etc/vultimail/config.json") as file:
    local = json.load(file)["protonlite"]
print(json.dumps(dict(expected=local, senders=["new@example.invalid"])))
PYTEST
  grep -q 'new@example.invalid' /etc/vultimail/config.json
  if runuser -u protonbridge -- sudo -n -l "$setup" --save-senders extra; then exit 1; fi
  if runuser -u protonbridge -- sudo -n -l "$setup" --save-filters extra; then exit 1; fi
  for enabled in true false; do
    python3 - "$enabled" <<'PYTEST' | delegated --save-filters
import json, sys
with open("/etc/vultimail/config.json") as file:
    local = json.load(file)["protonlite"]
print(json.dumps(dict(expected=local, enabled=json.loads(sys.argv[1]))))
PYTEST
    python3 - "$enabled" <<'PYTEST'
import json, sys
with open("/etc/vultimail/config.json") as file:
    local = json.load(file)["protonlite"]
assert local["grants"] == (["send", "filters"] if sys.argv[1] == "true" else ["send"])
PYTEST
  done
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
  # Approve an alias-only request against a synthetic active read-write account.
  # No GPG session or Proton credentials exist. The fake Vulti agent declines.
  owner_state=/home/protonbridge/.config/vultimail
  python3 - <<'PYTEST' | delegated --activate-lite
import json, pwd
from pathlib import Path
user = pwd.getpwnam("protonbridge")
local = dict(uid=user.pw_uid, token="b"*64, services=[], grants=["content"])
policy = Path(user.pw_dir)/".config/vultimail/protonlite.json"
policy.write_text(json.dumps(dict(local, simplelogin=False, user_id="fixture")))
policy.chmod(0o600)
import os
os.chown(policy,user.pw_uid,user.pw_gid)
print(json.dumps([local, ["@example.invalid"]]))
PYTEST
  alias_profile=/home/box/.config/vultimail/simplelogin-agent.json
  cat > "$alias_profile" <<'PROFILE'
{"bot":"box","simplelogin":["write"],"vulti":{"command":"/home/box/vulti-agent",
"simplelogin":{"id":"alias-fixture","site":"simplelogin.io","username":"fixture@example.invalid"}}}
PROFILE
  chmod 600 "$alias_profile"
  chown box "$alias_profile"
  before=$(sha256sum /etc/vultimail/config.json "$owner_state/protonlite.json" "$owner_state/agent.json")
  vultimail-arm --approve --simplelogin < "$alias_profile"
  if result=$(runuser -u box -- vultimail-connect --simplelogin 2>&1); then exit 1; fi
  [[ $result == *"Enrollment did not complete"* && $result != *synthetic-private* ]]
  test -f /home/box/alias-called
  test ! -e "$owner_state/simplelogin.json"
  if runuser -u box -- vultimail-connect --simplelogin; then exit 1; fi
  [[ $before == "$(sha256sum /etc/vultimail/config.json "$owner_state/protonlite.json" "$owner_state/agent.json")" ]]
  delegated --reset-lite
fi
worker=/opt/vultimail/vultimail-blood
[[ $(stat -c %U:%G:%a "$worker") == root:root:755 ]]
[[ ! -e /opt/vultimail/use-python-worker ]]
blood/verify-linux.sh "$worker"
bash tests/dav_linux.sh
python=/opt/vultimail/venv/bin/python
# Use a copy accessible to the unprivileged test account on both runners.
work=$(mktemp -d)
cp -R tests vendor deploy install-legacy.sh install.sh install-ubuntu.sh vultimail_cleanup.py vultimail_backup.py vultimail_dav.py vultidav.py vultidav_web.py vultimail_import.py vultimail.py lite.py providers.py native.py suite.py simplelogin.py "$work/"
chmod 755 "$work"
cd "$work"
runuser -u box -- /opt/vultimail/dav-venv/bin/python -B -m unittest discover -s tests -p "test_dav*.py" -v
"$python" -I -c 'import importlib.util; assert importlib.util.find_spec("protonlite") is None; assert importlib.util.find_spec("protonlite_provider.provider") is None'
runuser -u box -- /opt/vultimail/lite-venv/bin/python -B -m unittest discover -s tests -p test_invites.py -v
runuser -u box -- /opt/vultimail/lite-venv/bin/python -B -m unittest discover -s tests -p test_owner_workflows.py -v
runuser -u box -- env VULTIMAIL_BLOOD_BIN="$worker" VULTIMAIL_TEST_LITE_PYTHON=/opt/vultimail/lite-venv/bin/python "$python" -B -m unittest discover -s tests -v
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
        info = await session.initialize()
        assert info.serverInfo.version == "0.1.0", info.serverInfo
        names = {tool.name for tool in (await session.list_tools()).tools}
        assert {"empty_trash", "empty_spam", "rsvp_event"} <= names
        assert "send_email" not in names

asyncio.run(asyncio.wait_for(smoke(), 30))
PY
vultimail-ctl stop
test ! -S /run/vultimail.sock
