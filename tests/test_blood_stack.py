"""Exercise both native processes over stdio + Unix socket with a synthetic identity."""

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

WORKER = os.getenv("VULTIMAIL_BLOOD_BIN")
OWNER = os.getenv("VULTIMAIL_OWNER_BIN")


def rpc(method, params, ident=None):
    item = {"jsonrpc": "2.0", "method": method, "params": params}
    if ident is not None:
        item["id"] = ident
    return json.dumps(item) + "\n"


@unittest.skipUnless(WORKER and OWNER, "build the Blood worker and fixture owner")
class NativeStack(unittest.TestCase):
    def test_mail_roundtrip(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as directory:
            root = Path(directory)
            scope = {
                "uid": os.getuid(),
                "token": "a" * 64,
                "services": [],
                "grants": [],
                "folders": ["INBOX"],
            }
            (root / "config.json").write_text(
                json.dumps({"backend": "protonlite", "protonlite": scope})
            )
            with subprocess.Popen(
                [OWNER], env={"VULTIMAIL_OWNER_FIXTURE_DIR": directory, "PATH": ""}
            ) as owner:
                try:
                    for _ in range(500):
                        if (root / "socket").exists():
                            break
                        time.sleep(0.01)
                    self.assertTrue((root / "socket").is_socket())
                    requests = rpc("initialize", {"protocolVersion": "2025-06-18"}, 1)
                    requests += rpc("notifications/initialized", {})
                    for i, tool in enumerate(("list_unread_emails", "send_email"), 2):
                        requests += rpc(
                            "tools/call", {"name": tool, "arguments": {}}, i
                        )
                    result = subprocess.run(
                        [WORKER],
                        input=requests,
                        text=True,
                        capture_output=True,
                        timeout=10,
                        check=True,
                        env={
                            "PATH": "",
                            "CREDENTIALS_DIRECTORY": directory,
                            "VULTIMAIL_TEST_SOCKET": str(root / "socket"),
                        },
                    )
                    init, listing, denied = map(json.loads, result.stdout.splitlines())
                    self.assertIn("result", init)
                    self.assertIn("Synthetic message", json.dumps(listing["result"]))
                    self.assertTrue("error" in denied or denied["result"]["isError"])
                    self.assertNotIn("a" * 64, result.stdout)
                finally:
                    owner.terminate()
