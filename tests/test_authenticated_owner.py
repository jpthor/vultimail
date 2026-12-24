"""Mock transport only, over the same socket as the native owner."""

import json
import os
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from auth_fixture import TOKEN, prepare

MOCK = os.environ.get("VULTIMAIL_AUTH_MOCK_BIN")


@unittest.skipUnless(MOCK, "Requires the test-only native binary")
class OwnerTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(Path(MOCK).resolve().name, "vultimail-auth-mock")
        temp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.env = prepare(self.folder)
        self.sock = self.folder / "socket"

    def change(self, name, **kwargs):
        file = self.folder / name
        file.write_text(json.dumps({**json.loads(file.read_bytes()), **kwargs}))

    def start(self):
        proc = subprocess.Popen([MOCK], env=self.env, stdin=subprocess.DEVNULL)
        self.addCleanup(proc.wait, timeout=4)
        self.addCleanup(proc.terminate)
        for _ in range(400):
            if self.sock.is_socket():
                return
            self.assertIsNone(proc.poll())
            time.sleep(0.01)
        self.fail("no socket")

    def request(self, op="mail", token=TOKEN, **params):
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(5)
            client.connect(str(self.sock))
            client.sendall(
                json.dumps(
                    [
                        token,
                        op,
                        {"folder": "INBOX", "unread": False, "limit": 10, **params},
                    ]
                ).encode()
                + b"\n"
            )
            with client.makefile("rb") as f:
                return f.readline()

    def test_policy(self):
        self.start()
        self.assertIn(b"Synthetic message", self.request())
        self.assertEqual(self.request(token="wrong"), b"")
        for op in [
            "save_contact",
            "send_email",
            "read_email",
            "refresh",
            "login",
            "empty_trash",
        ]:
            self.assertIsNone(json.loads(self.request(op)))
        for bad in [
            {"folder": "Sent"},
            {"limit": 51},
            {"limit": True},
            {"page": 1},
            {"full_text": True},
        ]:
            self.assertIsNone(json.loads(self.request(**bad)))

    def test_blocked(self):
        self.change("policy.json", blocked_senders=["@EXAMPLE.INVALID"])
        self.start()
        self.assertEqual(json.loads(self.request())["messages"], [])

    def test_large_page(self):
        self.change("messages.json", pad="x" * 80000)
        self.start()
        self.assertIn(b"Synthetic message", self.request())

    def test_mismatch(self):
        self.change("users.json", User={"ID": "someone-else"})
        result = subprocess.run(
            [MOCK], env=self.env, timeout=5, capture_output=True, check=False
        )
        self.assertEqual(result.returncode, 3)
        self.assertFalse(self.sock.exists())
        self.assertEqual(result.stdout + result.stderr, b"")

    def test_reject_world_readable_policy(self):
        (self.folder / "policy.json").chmod(0o644)
        self.assertEqual(
            subprocess.run([MOCK], env=self.env, timeout=5, check=False).returncode, 2
        )
        self.assertFalse(self.sock.exists())
