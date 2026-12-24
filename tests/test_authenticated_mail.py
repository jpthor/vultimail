"""Authenticated mail through a private mock transport and temporary public fixtures."""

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


@unittest.skipUnless(MOCK, "Needs a mock-linked Blood owner")
class MailTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(Path(MOCK).resolve().name, "vultimail-auth-mock")
        tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = prepare(self.root)
        self.socket = self.root / "socket"
        self.row = json.loads((self.root / "messages.json").read_bytes())["Messages"][0]
        self.write("message", Message=self.row)

    def write(self, name, **fields):
        (self.root / (name + ".json")).write_text(json.dumps({"Code": 1000, **fields}))

    def start(self, *grants, folders=("INBOX",), **policy):
        path = self.root / "policy.json"
        record = json.loads(path.read_bytes())
        record.update(grants=grants, folders=folders, **policy)
        path.write_text(json.dumps(record))
        proc = subprocess.Popen([MOCK], env=self.env, stdin=subprocess.DEVNULL)
        self.addCleanup(proc.wait, timeout=5)
        self.addCleanup(proc.terminate)
        for _ in range(500):
            if self.socket.is_socket():
                return
            self.assertIsNone(proc.poll())
            time.sleep(0.01)
        self.fail("mock socket unavailable")

    def request(self, op="mail", **args):
        if op == "mail":
            args = {"folder": "INBOX", "limit": 10, "unread": False, **args}
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(5)
            client.connect(str(self.socket))
            client.sendall(json.dumps([TOKEN, op, args]).encode() + b"\n")
            with client.makefile("rb") as stream:
                return json.loads(stream.readline())

    def test_encrypted_body_and_search(self):
        subprocess.run(
            [
                "go",
                "test",
                "-mod=readonly",
                "-tags",
                "vmfixture",
                "-run",
                "^TestRecordFixture$",
                "-count=1",
                ".",
            ],
            cwd=Path(__file__).resolve().parents[1] / "proton" / "crypto",
            env={**os.environ, "VM_RECORD_FIXTURE": str(self.root)},
            check=True,
            timeout=120,
        )
        self.start("content", folders=["INBOX", "Archive"])
        result = self.request(query="private", full_text=True)
        token = result["messages"][0]["message_id"]
        self.assertNotIn("m1", token)
        args = {"folder": "INBOX", "message_id": token}
        body = self.request("read_email", **args)
        self.assertEqual(body["body"], "Private & synthetic\nZoë")
        self.assertFalse(body["truncated"])
        self.assertEqual(body["attachments"], [{"number": 1, "name": "one.txt"}])
        self.assertEqual(body["From"], ADDRESS)
        self.assertIsNone(
            self.request("read_email", folder="Archive", message_id=token)
        )
        self.assertIsNone(self.request("read_email", folder="INBOX", message_id="m1"))
        self.assertIsNone(self.request("organize_email", action="flag", **args))
        self.assertEqual(self.request(query="hidden", full_text=True)["messages"], [])
        self.write(
            "message",
            Message={**self.row, "Body": "unencrypted", "AddressID": "fixture-address"},
        )
        self.assertIsNone(self.request("read_email", **args))

    def test_scoped_counts(self):
        self.start("content", folders=["INBOX", "Trash"])
        self.write(
            "counts",
            Counts=[
                {"LabelID": "0", "Total": 10, "Unread": 3},
                {"LabelID": "4", "Total": 20, "Unread": 7},
            ],
        )
        self.assertEqual(
            self.request("list_folders"),
            {
                "folders": [
                    {"folder": "INBOX", "counts": {"MESSAGES": "10", "UNSEEN": "3"}},
                    {"folder": "Trash", "counts": {}},
                ]
            },
        )
        self.assertIsNone(self.request(folder="Spam"))
        self.write("counts", Counts=[{"LabelID": "0", "Total": 1, "Unread": 2}])
        self.assertIsNone(self.request("list_folders"))

    def test_grants_and_organization(self):
        self.start("organize", folders=["INBOX", "Trash", "Spam", "Archive", "Sent"])
        token = self.request()["messages"][0]["message_id"]
        args = {"folder": "INBOX", "message_id": token}
        self.assertIsNone(self.request("list_folders"))
        self.assertIsNone(self.request("read_email", **args))
        self.assertIsNone(self.request(full_text=True, query="hello"))
        for action in ["read", "unread", "flag", "unflag"]:
            self.write(
                action, Code=1001, Responses=[{"ID": "m1", "Response": {"Code": 1000}}]
            )
            self.assertEqual(
                self.request("organize_email", action=action, **args),
                {"accepted": True},
            )
        for dest in ["INBOX", "Sent", "Not allowed"]:
            self.assertIsNone(
                self.request("organize_email", action="move", destination=dest, **args)
            )
        for route, name in [
            ("archive", "archive_email"),
            ("spam", "move_to_spam"),
            ("trash", "delete_email"),
        ]:
            self.write(route)
            args["message_id"] = self.request()["messages"][0]["message_id"]
            self.assertEqual(self.request(name, **args), {"accepted": True})
            self.assertIsNone(self.request(name, **args))
        self.assertIsNone(self.request("empty_trash"))

    def test_recheck_message_and_batch_response(self):
        self.start("organize", blocked_senders=["blocked@example.invalid"])
        token = self.request()["messages"][0]["message_id"]
        args = {"folder": "INBOX", "message_id": token, "action": "read"}
        self.write("read")
        for change in [
            {"Sender": {"Address": "blocked@example.invalid"}},
            {"LabelIDs": ["4"]},
            {"ID": "other"},
        ]:
            self.write("message", Message={**self.row, **change})
            self.assertIsNone(self.request("organize_email", **args))
        self.write("message", Message=self.row)
        for responses in [
            [],
            [{"ID": "m1", "Response": {"Code": 4000}}],
            [{"ID": "other", "Response": {"Code": 1000}}],
        ]:
            self.write("read", Code=1001, Responses=responses)
            self.assertIsNone(self.request("organize_email", **args))

    def test_arrivals_and_pages(self):
        self.start("content")
        previous = self.request()
        self.assertIsNone(
            self.request("read_email", folder="INBOX", message_id=previous["cursor"])
        )
        self.write(
            "messages",
            Messages=[
                {**self.row, "ID": f"m{i}", "Subject": str(i)} for i in (3, 2, 1)
            ],
        )
        first = self.request(after_id=previous["cursor"], limit=1)
        self.assertEqual(first["messages"][0]["Subject"], "2")
        self.assertTrue(first["more_new"])
        self.assertEqual(
            self.request(after_id=first["cursor"])["messages"][0]["Subject"], "3"
        )
        self.assertEqual(self.request(limit=1)["next_offset"], 1)
        self.assertEqual(self.request(offset=1)["messages"][0]["Subject"], "2")
        self.assertIsNone(self.request(after_id="raw"))
        self.assertIsNone(self.request(page=1001))
        self.assertIsNone(self.request(offset=100))
        self.assertIsNone(self.request(full_text=True, query=""))

    def test_custom_folder_and_label_bindings(self):
        self.start("folders", "content", "organize")
        tag = {"ID": "tag-id", "Name": "To review", "Type": 1}
        folder = {"ID": "folder-id", "Name": "Filed", "Type": 3}
        self.write("labels", Labels=[tag])
        self.write("folders", Labels=[folder])
        self.write("counts", Counts=[])
        self.write("filed")
        self.write("tag")
        names = [item["folder"] for item in self.request("list_folders")["folders"]]
        self.assertEqual(names, ["INBOX", "Labels/To review", "Folders/Filed"])
        args = {
            "folder": "INBOX",
            "message_id": self.request()["messages"][0]["message_id"],
        }
        for action, dest in [("copy", "Labels/To review"), ("move", "Folders/Filed")]:
            self.assertIsNone(
                self.request(
                    "organize_email",
                    **args,
                    action="copy" if action == "move" else "move",
                    destination=dest,
                )
            )
            self.assertEqual(
                self.request("organize_email", **args, action=action, destination=dest),
                {"accepted": True},
            )
        moved = {**self.row, "LabelIDs": ["folder-id"], "Body": ""}
        self.write("messages", Messages=[moved])
        self.write("message", Message=moved)
        src = "Folders/Filed"
        token = self.request(folder=src)["messages"][0]["message_id"]
        self.assertEqual(
            self.request("read_email", folder=src, message_id=token)["body"], ""
        )
        self.write("folders", Folders=[], Labels=[{**folder, "ID": "different"}])
        self.write("message", Message={**moved, "LabelIDs": ["different"]})
        self.assertIsNone(self.request("read_email", folder=src, message_id=token))
        self.write("folders", Labels=[folder, {**folder, "ID": "different"}])
        self.assertIsNone(self.request("list_folders"))

    def test_system_only_policy_rejects_custom_folder(self):
        self.start("content", "organize")
        self.write("labels", Labels=[])
        self.write("folders", Labels=[{"ID": "folder-id", "Name": "Filed", "Type": 3}])
        self.assertIsNone(self.request(folder="Folders/Filed"))
        token = self.request()["messages"][0]["message_id"]
        self.assertIsNone(
            self.request(
                "organize_email",
                folder="INBOX",
                message_id=token,
                action="move",
                destination="Folders/Filed",
            )
        )
