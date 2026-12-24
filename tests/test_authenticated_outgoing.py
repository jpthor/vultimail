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

    def scheduled(self):
        return dict(
            self.email, send_at="2039-07-02T09:00:00+04:00", timezone="Asia/Dubai"
        )

    def test_schedule_needs_separate_grant(self):
        self.start("send", "content")
        self.assertIsNone(self.call("schedule_email", **self.scheduled()))
        self.assertIsNone(self.call("send_email", **self.scheduled()))
        self.assertFalse((self.root / "draft.request").exists())

    def test_schedule_rejects_untrusted_clock_or_invalid_zone(self):
        self.start("send", "schedule")
        for change in [
            {"timezone": "Local"},
            {"timezone": "../Asia/Dubai"},
            {"timezone": "UTC"},
            {"send_at": "2039-07-02T09:00:00"},
            {"send_at": "2039-07-02T09:00:00.5+04:00"},
            {"send_at": "2020-07-02T09:00:00+04:00"},
            {"send_at": "2039-02-29T09:00:00+04:00"},
            {"send_at": "2039-03-13T02:30:00-05:00", "timezone": "America/New_York"},
            {"send_at": "", "timezone": ""},
            {"zone_offset_seconds": 14400},
            {"now_ms": 1},
            {"recipients": []},
            {"body": ""},
            {"confirmation": False},
        ]:
            with self.subTest(change=change):
                self.assertIsNone(
                    self.call("schedule_email", **{**self.scheduled(), **change})
                )
        self.assertFalse((self.root / "draft.request").exists())

    def test_schedule_approval_binds_exact_content_and_time(self):
        self.start("send", "schedule")
        params = self.scheduled()
        for change in [
            {"body": "not approved"},
            {"recipients": ["changed@example.invalid"]},
            {"send_at": "2039-07-02T05:00:00Z", "timezone": "UTC"},
            {"send_at": "2039-07-02T09:01:00+04:00"},
        ]:
            review = self.call("schedule_email", **params)
            self.assertTrue(review["requires_confirmation"])
            self.assertEqual(review["body"], self.email["body"])
            self.assertEqual(review["to"], self.email["recipients"])
            self.assertEqual(review["delivery_time"], 2193195600)
            token = review["confirmation"]
            self.assertIsNone(
                self.call("schedule_email", **{**params, **change}, confirmation=token)
            )
            self.assertIsNone(self.call("schedule_email", **params, confirmation=token))
        self.assertFalse((self.root / "draft.request").exists())
        review = self.call("schedule_email", **params)
        token = review["confirmation"]
        self.assertEqual(
            self.call("schedule_email", **params, confirmation=token),
            {"scheduled": True, "sent": False, "delivery_time": 2193195600},
        )
        self.assertIsNone(self.call("schedule_email", **params, confirmation=token))
        payload = json.loads((self.root / "send.request").read_bytes())
        self.assertEqual(payload["DeliveryTime"], 2193195600)
        self.assertNotIn(self.email["body"], str(payload))
        self.assertTrue(payload["Packages"])

    def test_scheduled_reply_rechecks_source_and_cc(self):
        self.start("send", "schedule", "content")
        result = self.call("mail", folder="INBOX", limit=10, unread=False)
        file = self.root / "message.json"
        row = json.loads(file.read_bytes())["Message"]
        row.update(
            ParsedHeaders={"Reply-To": "Fixture <reply@example.invalid>"},
            CCList=[{"Address": ADDRESS}, {"Address": "extra@example.invalid"}],
            BCCList=[{"Address": "private@example.invalid"}],
        )
        self.write("message", Message=row)
        params = {
            "sender": ADDRESS,
            "folder": "INBOX",
            "message_id": result["messages"][0]["message_id"],
            "body": "Reviewed reply",
            "send_at": "2039-07-02T05:00:00Z",
            "timezone": "UTC",
        }
        review = self.call("reply_all", **params)
        self.assertEqual(
            review["to"], ["reply@example.invalid", "reader@example.invalid"]
        )
        self.assertEqual(review["cc"], ["extra@example.invalid"])
        row["ParsedHeaders"]["Reply-To"] = "changed@example.invalid"
        self.write("message", Message=row)
        self.assertIsNone(
            self.call("reply_all", **params, confirmation=review["confirmation"])
        )
        self.assertFalse((self.root / "draft.request").exists())
        review = self.call("reply_all", **params)
        done = self.call("reply_all", **params, confirmation=review["confirmation"])
        self.assertTrue(done["scheduled"])
        draft = json.loads((self.root / "draft.request").read_bytes())
        self.assertEqual((draft["Action"], draft["ParentID"]), (1, "m1"))
        self.assertEqual(
            draft["Message"]["CCList"][0]["Address"], "extra@example.invalid"
        )
        self.assertFalse(draft["Message"]["BCCList"])
        payload = json.loads((self.root / "send.request").read_bytes())
        self.assertEqual(payload["DeliveryTime"], 2193195600)
        self.assertIn("extra@example.invalid", payload["Packages"][0]["Addresses"])
        self.assertNotIn("private@example.invalid", str(payload))

    def test_immediate_reply_all_without_schedule_grant(self):
        self.start("send", "content")
        result = self.call("mail", folder="INBOX", limit=10, unread=False)
        params = {
            "sender": ADDRESS,
            "folder": "INBOX",
            "message_id": result["messages"][0]["message_id"],
            "body": "Immediate reply",
        }
        self.assertIsNone(
            self.call(
                "reply_all", **params, send_at="2039-07-02T05:00:00Z", timezone="UTC"
            )
        )
        file = self.root / "message.json"
        row = json.loads(file.read_bytes())["Message"]
        for headers in [
            {"Reply-To": "a@example.invalid", "reply-to": "b@example.invalid"},
            {"Reply-To": "a@example.invalid\r\nCc: b@example.invalid"},
            {"Reply-To": ["a@example.invalid"]},
        ]:
            self.write("message", Message={**row, "ParsedHeaders": headers})
            self.assertIsNone(self.call("reply_all", **params))
        self.write("message", Message=row)
        review = self.call("reply_all", **params)
        self.assertEqual(review["to"], ["reader@example.invalid"])
        self.assertEqual(review["delivery_time"], 0)
        self.assertFalse((self.root / "draft.request").exists())
        self.assertEqual(
            self.call("reply_all", **params, confirmation=review["confirmation"]),
            {"scheduled": False, "sent": True, "delivery_time": 0},
        )
        self.assertNotIn(
            "DeliveryTime", json.loads((self.root / "send.request").read_bytes())
        )
