"""Exercise the standalone owner over a private Unix socket with synthetic rows."""

import json
import os
import socket
import stat
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

BINARY = os.environ.get("VULTIMAIL_OWNER_BIN")
TOKEN = "a" * 64
MAIL = {"folder": "INBOX", "limit": 10, "unread": False}


@unittest.skipUnless(BINARY, "Set VULTIMAIL_OWNER_BIN to the compiled fixture server")
class BloodOwner(unittest.TestCase):
    def start(self, scope="metadata"):
        root = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "socket"
        env = {
            "VULTIMAIL_OWNER_FIXTURE_DIR": root.name,
            "VULTIMAIL_OWNER_FIXTURE_SCOPE": scope,
        }
        server = subprocess.Popen([BINARY], env=env)
        self.addCleanup(server.wait, timeout=3)
        self.addCleanup(server.terminate)
        deadline = time.monotonic() + 5
        while not self.path.exists():
            self.assertIsNone(server.poll())
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def frame(self, data):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(4)
            client.connect(str(self.path))
            client.sendall(data)
            with client.makefile("rb") as reply:
                return reply.readline()

    def invoke(self, name, **args):
        data = json.dumps([TOKEN, name, args]).encode()
        return json.loads(self.frame(data + b"\n"))

    def listing(self, **kwargs):
        return self.invoke("mail", **(MAIL | kwargs))

    def test_startup_guard(self):
        self.assertEqual(
            subprocess.run([BINARY], env={}, timeout=3, check=False).returncode, 2
        )
        with tempfile.TemporaryDirectory(dir="/tmp") as root:
            env = {"VULTIMAIL_OWNER_FIXTURE_DIR": root}
            path = Path(root) / "socket"
            path.write_text("existing")
            self.assertNotEqual(
                subprocess.run([BINARY], env=env, timeout=3, check=False).returncode, 0
            )
            self.assertEqual(path.read_text(), "existing")

    def test_envelope_and_token(self):
        self.start()
        self.assertEqual(self.frame(b'["wrong","mail",{}]\n'), b"")
        self.assertEqual(self.frame(b'{"bad":true}\n'), b"null\n")
        line = (
            b'["'
            + TOKEN.encode()
            + b'","mail",{"folder":"INBOX","limit":1,"unread":false,"l\\u0069mit":1}]\n'
        )
        self.assertEqual(self.frame(line), b"null\n")
        self.assertIsNone(self.invoke("provider.enabled", grants=["send"]))
        self.assertIsNone(self.invoke("send_email"))
        self.assertEqual(len(self.listing()["messages"]), 1)

    def test_metadata_scope(self):
        self.start()
        result = self.listing()
        self.assertEqual(set(result), {"recent_only", "page", "more_pages", "messages"})
        self.assertEqual(
            set(result["messages"][0]), {"From", "Subject", "Date", "unread"}
        )
        self.assertEqual(
            self.listing(query="sYNthetic")["messages"], result["messages"]
        )
        self.assertFalse(self.listing(query="body")["messages"])
        for kwargs in (
            {"limit": True},
            {"limit": 1.5},
            {"limit": 51},
            {"limit": 0},
            {"offset": 1},
            {"page": 1},
            {"folder": "Trash"},
            {"query": "body", "full_text": True},
            {"grants": ["content"]},
            {"query": None},
            {"unread": 0},
        ):
            with self.subTest(kwargs=kwargs):
                self.assertIsNone(self.listing(**kwargs))
        for op in (
            "list_folders",
            "empty_trash",
            "read_email",
            "organize_email",
            "empty_spam",
        ):
            self.assertIsNone(self.invoke(op))

    def test_folder_scoping(self):
        self.start("full")
        result = self.listing()
        ident = result["messages"][0]["message_id"]
        self.assertEqual(self.listing(after_id=result["cursor"])["messages"], [])
        self.assertIsNone(self.listing(folder="Spam", after_id=result["cursor"]))
        self.assertEqual(len(self.listing(query="body", full_text=True)["messages"]), 1)
        self.assertIsNone(self.invoke("read_email", folder="Spam", message_id=ident))
        row = {"folder": "INBOX", "message_id": ident}
        self.assertEqual(self.invoke("read_email", **row)["body"], "Fixture body")
        self.assertEqual(
            self.invoke("organize_email", action="read", **row), {"accepted": True}
        )
        self.assertFalse(self.listing(unread=True)["messages"])
        self.assertEqual(self.invoke("archive_email", **row), {"accepted": True})
        self.assertIsNone(self.invoke("read_email", **row))
        self.assertIsNone(self.invoke("read_email", folder="Archive", message_id=ident))
        moved = self.listing(folder="Archive")["messages"][0]
        self.assertNotEqual(moved["message_id"], ident)

    def test_cleanup_scoped_and_single_use(self):
        self.start("full")
        trash = self.invoke("empty_trash")
        spam = self.invoke("empty_spam")
        self.assertEqual(trash["eligible"], 1)
        self.assertRegex(trash["preview"], r"^[a-f0-9]{64}$")
        self.assertIsNone(self.invoke("empty_spam", confirmation=trash["preview"]))
        self.assertIsNone(self.invoke("empty_spam", confirmation=spam["preview"]))
        self.assertEqual(
            self.invoke("empty_trash", confirmation=trash["preview"]),
            {"folder": "Trash", "removed": 1, "remaining": 0},
        )
        self.assertIsNone(self.invoke("empty_trash", confirmation=trash["preview"]))
        self.assertEqual(
            self.invoke("empty_trash"),
            {"folder": "Trash", "eligible": 0, "preview": ""},
        )
        self.assertEqual(self.invoke("empty_spam")["eligible"], 1)

    def test_changed_snapshot_and_explicit_repreview(self):
        self.start("full")
        token = self.invoke("empty_trash")["preview"]
        ident = self.listing()["messages"][0]["message_id"]
        self.assertEqual(
            self.invoke("delete_email", folder="INBOX", message_id=ident),
            {"accepted": True},
        )
        self.assertIsNone(self.invoke("empty_trash", confirmation=token))
        self.assertEqual(self.invoke("empty_trash")["eligible"], 2)
        revision = self.invoke("empty_trash")
        self.assertIsNone(self.invoke("empty_trash", confirmation=token))
        self.assertIsNone(self.invoke("empty_trash", confirmation=revision["preview"]))
        self.assertEqual(len(self.listing(folder="Trash")["messages"]), 2)

    def test_dav_inventory_and_bound_calendar(self):
        self.start("full")
        account = self.invoke(
            "check_contact_account", address="fixture@example.invalid"
        )
        self.assertTrue(account["matches"])
        self.assertEqual(
            self.invoke("check_contact_account", address="other@example.invalid"),
            {"matches": False},
        )
        pins = self.invoke("list_calendars", supports_pins=True)
        self.assertEqual(pins["account_identity"], account["account_identity"])
        calendar = pins["identities"]["default"]
        self.assertRegex(calendar, r"^[0-9a-f]{64}$")
        self.assertNotEqual(calendar, account["account_identity"])
        for service in ("contacts", "calendar"):
            self.assertEqual(self.invoke("probe", service=service), {"ok": True})
        index = self.invoke("contacts", records=True, page=0)
        self.assertEqual(index["total"], 1)
        self.assertFalse(index["more"])
        entry = index["items"][0]
        self.assertRegex(entry["revision"], r"^[a-f0-9]{64}$")
        card = self.invoke("read_contact", path=entry["contact_id"])
        self.assertIn("UID:c1\r\n", card["content"])
        self.assertNotEqual(card["etag"], entry["revision"])
        listed = self.invoke("contacts", limit=10, query="demo")["items"][0]
        self.assertEqual(listed["contact_id"], card["path"])
        export = self.invoke("contacts", records=True, export=True)["items"][0]
        self.assertEqual(card["content"], export["content"])
        self.assertEqual(export["contact_id"], card["path"])

        def bound(action, fields, pin=calendar):
            return self.invoke(
                "bound_calendar", action=action, fields=fields, identity=pin
            )

        window = {"start": "20261224T000000Z", "end": "20261225T000000Z", "limit": 50}
        self.assertIsNone(bound("calendar", window, account["account_identity"]))
        self.assertIsNone(bound("calendar", window | {"calendar": "other"}))
        self.assertIsNone(bound("calendar", window | {"start": "20261001T000000Z"}))
        self.assertEqual(
            bound("calendar", window | {"end": "20261224T100000Z"})["items"], []
        )
        event = bound("calendar", window)["items"][0]
        self.assertEqual(event["start_epoch"], 1798106400)
        fields = {"path": event["event_id"]}
        record = bound("read_event", fields)
        self.assertIn("UID:e1\r\n", record["content"])
        self.assertEqual(record, self.invoke("read_event", **fields))
        self.assertIsNone(bound("read_event", fields, "b" * 64))
        self.assertIsNone(bound("read_event", {"path": card["path"]}))
        self.assertIsNone(self.invoke("read_contact", **fields))
        self.assertIsNone(bound("read_contact", {"path": card["path"]}))
        self.assertIsNone(
            self.invoke("read_event", calendar_identity=calendar, **fields)
        )

    def test_dav_rejects_metadata_and_old_handles(self):
        self.start("full")
        old = self.invoke("contacts", records=True)["items"][0]["contact_id"]
        self.start("full")
        self.assertIsNone(self.invoke("read_contact", path=old))
        self.assertIsNone(self.invoke("contacts", records=True, page=False))
        self.assertIsNone(self.invoke("contacts", records=True, export="yes"))
        self.assertIsNone(self.invoke("contacts", records=True, page=1))
        self.start()
        self.assertIsNone(self.invoke("contacts", records=True))
        self.assertIsNone(self.invoke("list_calendars", supports_pins=True))
        self.assertIsNone(self.invoke("read_contact", path=old))
        self.assertIsNone(
            self.invoke("check_contact_account", address="fixture@example.invalid")
        )
