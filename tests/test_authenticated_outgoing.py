"""Synthetic-only draft, send and attachment tests. No live mail or account."""

import base64
import hashlib
import json
import os
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from auth_fixture import ADDRESS, TOKEN, prepare

MOCK = os.environ.get("VULTIMAIL_AUTH_MOCK_BIN")


@unittest.skipUnless(MOCK, "build the mock-linked owner")
class OutgoingTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(Path(MOCK).resolve(strict=True).name, "vultimail-auth-mock")
        temp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = prepare(self.root)
        self.env["VM_MAIL_CAPTURE"] = "1"
        self.env["PATH"] = ""
        self.sock = self.root / "socket"
        self.email = {
            "sender": ADDRESS,
            "recipients": ["to+tag@example.invalid"],
            "body": "Private fixture text ☃",
            "subject": "Synthetic subject",
        }
        self.write("draft", Message={"ID": "draft-1"})
        self.write("send", Sent={"ID": "sent-1"})
        self.write("upload", Attachment={"ID": "file-1"})

    def write(self, filename, **kwargs):
        file = self.root / (filename + ".json")
        file.write_text(json.dumps({"Code": 1000, **kwargs}))
        file.chmod(0o600)

    def start(self, *grants, keys=True):
        if keys:
            subprocess.run(
                [
                    "go",
                    "test",
                    "-mod=readonly",
                    "-tags",
                    "vmfixture",
                    "-run",
                    "^TestOutgoingFixture$",
                    "-count=1",
                    ".",
                ],
                cwd=Path(__file__).resolve().parents[1] / "proton" / "crypto",
                env={**os.environ, "VM_RECORD_FIXTURE": str(self.root)},
                check=True,
                timeout=120,
            )
        file = self.root / "policy.json"
        file.write_text(
            json.dumps(
                {**json.loads(file.read_text()), "grants": grants, "senders": [ADDRESS]}
            )
        )
        owner = subprocess.Popen([MOCK], env=self.env, stdin=subprocess.DEVNULL)
        self.addCleanup(owner.wait, timeout=5)
        self.addCleanup(owner.terminate)
        for _ in range(2000):
            if self.sock.is_socket():
                return
            self.assertIsNone(owner.poll())
            time.sleep(0.01)
        self.fail("mock owner socket missing")

    def call(self, op, **args):
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(20)
            client.connect(str(self.sock))
            client.sendall(json.dumps([TOKEN, op, args]).encode() + b"\n")
            with client.makefile("rb") as stream:
                return json.loads(stream.readline())

    def test_draft_approved_sender_only(self):
        self.start("draft")
        for change in [
            {"sender": "other@example.invalid"},
            {"recipients": []},
            {"subject": "test\nCc: other@example.invalid"},
            {"recipients": [ADDRESS, ADDRESS.upper()]},
            {"files": {"a": "0" * 64}},
        ]:
            self.assertIsNone(self.call("save_draft", **{**self.email, **change}))
        self.assertIsNone(self.call("send_email", **self.email))
        self.assertFalse((self.root / "draft.request").exists())
        self.assertEqual(self.call("save_draft", **self.email), {"saved": True})
        draft = json.loads((self.root / "draft.request").read_bytes())
        self.assertTrue(
            draft["Message"]["Body"].startswith("-----BEGIN PGP MESSAGE-----")
        )
        self.assertNotIn("Private fixture text", json.dumps(draft))
        self.assertFalse((self.root / "send.request").exists())

    def test_internal_send_with_signed_invitation(self):
        self.start("send")
        self.assertIsNone(self.call("save_draft", **self.email))
        self.assertIsNone(
            self.call("send_email", **self.email, invitation="METHOD:REQUEST")
        )
        event = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nMETHOD:REPLY\r\nEND:VCALENDAR\r\n"
        self.assertEqual(
            self.call("send_email", **self.email, invitation=event), {"sent": True}
        )
        form = (self.root / "upload.request").read_bytes()
        for part in [
            b"KeyPackets",
            b"DataPacket",
            b"Signature",
            b"reply.ics",
            b"draft-1",
        ]:
            self.assertIn(part, form)
        self.assertNotIn(b"BEGIN:VCALENDAR", form)
        (package,) = json.loads((self.root / "send.request").read_bytes())["Packages"]
        self.assertEqual(package["Type"], 1)
        self.assertNotIn("BodyKey", package)
        target = package["Addresses"][self.email["recipients"][0]]
        self.assertTrue(target["BodyKeyPacket"])
        self.assertTrue(target["AttachmentKeyPackets"]["file-1"])

    def test_no_implicit_external_downgrade(self):
        self.start("send")
        for kind in [0, 1, 3]:
            self.write("keys", RecipientType=kind, Keys=[])
            self.assertIsNone(self.call("send_email", **self.email))
        self.assertFalse((self.root / "draft.request").exists())
        self.write("keys", RecipientType=2, Keys=[])
        self.assertEqual(self.call("send_email", **self.email), {"sent": True})
        (package,) = json.loads((self.root / "send.request").read_bytes())["Packages"]
        self.assertEqual(package["Type"], 4)
        self.assertEqual(package["BodyKey"]["Algorithm"], "aes256")
        self.assertEqual(len(base64.b64decode(package["BodyKey"]["Key"])), 32)

    def test_attachments_are_scoped_and_authenticated(self):
        self.start("content", "attachments")
        result = self.call("mail", folder="INBOX", limit=10, unread=False)
        args = {
            "folder": "INBOX",
            "number": 1,
            "message_id": result["messages"][0]["message_id"],
        }
        for change in [
            {"folder": "Spam"},
            {"number": 0},
            {"number": True},
            {"number": 2},
            {"message_id": "m1"},
        ]:
            self.assertIsNone(self.call("read_attachment", **{**args, **change}))
        data = b"\xef\xbb\xbf" + ("é" * 12001).encode()
        reply = self.call("read_attachment", **args)
        self.assertEqual(
            reply,
            {
                "name": "note.txt",
                "type": "text/plain",
                "body": "é" * 12000,
                "truncated": True,
            },
        )
        reply = self.call("download_attachment", **args)
        self.assertEqual(hashlib.sha256(data).hexdigest(), reply["sha256"])
        self.assertEqual(base64.b64decode(reply["base64"]), data)
        self.assertIsNone(self.call("save_attachment", **args, path="note.txt"))
        self.write("attachment", Data="Y3JhcA==")
        self.assertIsNone(self.call("download_attachment", **args))

    def test_forward_as_message_encrypts_the_reconstructed_eml(self):
        self.start("draft", "content", "attachments")
        result = self.call("mail", folder="INBOX", limit=10, unread=False)
        token = result["messages"][0]["message_id"]
        params = {
            **self.email,
            "folder": "INBOX",
            "forward_id": token,
            "forward_as_message": True,
        }
        self.assertIsNone(self.call("save_draft", **params, reply_id=token))
        self.assertEqual(self.call("save_draft", **params), {"saved": True})
        form = (self.root / "upload.request").read_bytes()
        self.assertIn(b"forwarded.eml", form)
        self.assertIn(b"message/rfc822", form)
        self.assertNotIn(b"Forwarded fixture text", form)
        self.assertNotIn(b"note.txt", form)
        self.assertFalse((self.root / "send.request").exists())

    def test_forward_cannot_include_unapproved_attachments(self):
        self.start("draft", "content")
        result = self.call("mail", folder="INBOX", limit=10, unread=False)
        token = result["messages"][0]["message_id"]
        params = {**self.email, "folder": "INBOX", "forward_id": token}
        self.assertIsNone(self.call("save_draft", **params, forward_as_message=True))
        self.assertFalse((self.root / "draft.request").exists())
        self.assertEqual(self.call("save_draft", **params), {"saved": True})
        self.assertFalse((self.root / "upload.request").exists())
