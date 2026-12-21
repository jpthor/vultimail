#!/bin/bash
# For disposable CI hosts only. Exercise the installed service without real mail.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
useradd --create-home box
if [[ $1 == systemd ]]; then
  ./install-ubuntu.sh box --protonlite
  systemctl is-active vultimail.socket
else
  ./install.sh box --protonlite
  vultimail-ctl status
fi
python=/opt/vultimail/venv/bin/python
# Use a copy accessible to the unprivileged test account on both runners.
work=$(mktemp -d)
cp -R tests deploy install.sh install-ubuntu.sh vultimail.py lite.py suite.py simplelogin.py management.py configure.py "$work/"
chmod 755 "$work"
cd "$work"
"$python" -I -c 'import importlib.util; assert importlib.util.find_spec("protonlite") is None'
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
vultimail-ctl stop
test ! -S /run/vultimail.sock
