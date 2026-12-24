"""The native MCP worker talking to a synthetic, mock-linked authenticated owner."""

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from auth_fixture import ADDRESS, TOKEN, prepare

WORKER = os.getenv("VULTIMAIL_BLOOD_BIN")
MOCK = os.getenv("VULTIMAIL_AUTH_MOCK_BIN")


@unittest.skipUnless(WORKER and MOCK, "requires the Blood worker and mock-linked owner")
class AuthenticatedMCP(unittest.TestCase):
    def roundtrip(self, *, expired=False, suite=False, **policy):
        owner_bin = Path(MOCK).resolve(strict=True)
        self.assertEqual(owner_bin.name, "vultimail-auth-mock")
        worker = Path(WORKER).resolve(strict=True)
        with tempfile.TemporaryDirectory(dir="/tmp") as directory:
            root = Path(directory)
            env = prepare(root, expired=expired)
            env["PATH"] = ""
            if suite:
                emails = [
                    {
                        "Name": "Test Person",
                        "Email": ADDRESS,
                        "ContactID": "private-id",
                    },
                    {"Name": "Another Person", "Email": "second@example.invalid"},
                ]
                path = root / "emails.json"
                path.write_text(
                    json.dumps({"Code": 1000, "Total": 2, "ContactEmails": emails})
                )
                path.chmod(0o600)
            if policy:
                file = root / "policy.json"
                file.write_text(json.dumps({**json.loads(file.read_text()), **policy}))
            scope = {
                "uid": os.getuid(),
                "token": TOKEN,
                "services": ["calendar", "contacts"] if suite else [],
                "grants": [],
                "folders": ["INBOX"],
            }
            (root / "config.json").write_text(
                json.dumps({"backend": "protonlite", "protonlite": scope})
            )
            sock = root / "socket"
            requests = [
                {
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-06-18"},
                },
                {"method": "notifications/initialized"},
                {"id": 2, "method": "tools/list", "params": {}},
            ]
            for ident, (name, args) in enumerate(
                [
                    ("capabilities", {"check_services": True}),
                    ("list_contacts", {"limit": 1}),
                    ("search_contacts", {"query": "TEST person"}),
                    (
                        "list_events",
                        {"start": "20261224T000000Z", "end": "20261225T000000Z"},
                    ),
                ]
                if suite
                else [
                    ("list_unread_emails", {}),
                    ("search_emails", {"query": "synthetic"}),
                    ("search_emails", {"query": "missing"}),
                    ("read_email", {"message_id": "m1", "folder": "INBOX"}),
                    ("list_unread_emails", {"folder": "Sent"}),
                ],
                3,
            ):
                requests.append(
                    {
                        "id": ident,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": args},
                    }
                )
            frames = "".join(
                json.dumps({"jsonrpc": "2.0", **r}) + "\n" for r in requests
            )
            with subprocess.Popen(
                [str(owner_bin)], cwd=root, env=env, stdin=subprocess.DEVNULL
            ) as owner:
                try:
                    for _ in range(500):
                        if sock.is_socket():
                            break
                        self.assertIsNone(owner.poll())
                        time.sleep(0.01)
                    self.assertTrue(sock.is_socket())
                    reply = subprocess.run(
                        [str(worker)],
                        cwd=root,
                        env={
                            "PATH": "",
                            "CREDENTIALS_DIRECTORY": directory,
                            "VULTIMAIL_TEST_SOCKET": str(sock),
                        },
                        input=frames,
                        text=True,
                        capture_output=True,
                        timeout=10,
                        check=True,
                    )
                finally:
                    owner.terminate()
            for private in (
                TOKEN,
                "fixture-uid",
                "fixture-access",
                "fixture-refresh",
                "expired-token",
                "fixture-rotated",
                "fixture-next",
            ):
                self.assertFalse(private in reply.stdout or private in reply.stderr)
            self.assertNotIn("Synthetic message", reply.stderr)
            out = [json.loads(line) for line in reply.stdout.splitlines()]
            if suite:
                self.assertNotIn("private-id", reply.stdout)
                self.assertNotIn("SharedKeyPacket", reply.stdout)
                self.assertEqual([m["id"] for m in out], list(range(1, 7)))
                return [m["result"] for m in out[2:]]
            self.assertEqual([m["id"] for m in out], list(range(1, 8)))
            names = {t["name"] for t in out[1]["result"]["tools"]}
            self.assertTrue({"list_unread_emails", "search_emails"} <= names)
            self.assertTrue(
                names.isdisjoint(
                    {"send_email", "read_email", "delete_email", "read_contact"}
                )
            )
            for denied in out[5:]:
                self.assertTrue("error" in denied or denied["result"]["isError"])
            return [m["result"] for m in out[2:5]]

    def test_worker_summary_services(self):
        caps, contacts, search, events = self.roundtrip(
            suite=True, worker_contacts=True, worker_calendar=True
        )
        self.assertIn("connected", json.dumps(caps["structuredContent"]))
        expected = [{"name": "Test Person", "email": ADDRESS}]
        self.assertEqual(contacts["structuredContent"]["items"], expected)
        self.assertTrue(contacts["structuredContent"]["more"])
        self.assertEqual(search["structuredContent"]["items"], expected)
        self.assertFalse(search["structuredContent"]["more"])
        (event,) = events["structuredContent"]["items"]
        self.assertEqual(event["title"], "Fixture meeting")
        self.assertNotIn("event_id", event)

    def test_dav_permissions_do_not_grant_worker_summaries(self):
        caps, *calls = self.roundtrip(suite=True)
        self.assertIn("unavailable", json.dumps(caps["structuredContent"]))
        self.assertTrue(all(item["isError"] for item in calls))

    def test_bound_metadata_after_refresh(self):
        unread, found, empty = self.roundtrip(expired=True)
        for response in (unread, found):
            self.assertFalse(response["isError"])
            self.assertEqual(
                response["structuredContent"]["messages"],
                [
                    {
                        "From": ADDRESS,
                        "Subject": "Synthetic message",
                        "Date": "2025-01-01T00:00:00+00:00",
                        "unread": True,
                    }
                ],
            )
        self.assertEqual(empty["structuredContent"]["messages"], [])

    def test_owner_blocklist_applies_to_both_tools(self):
        for result in self.roundtrip(blocked_senders=["@EXAMPLE.INVALID"]):
            self.assertEqual(result["structuredContent"]["messages"], [])

    def test_owner_can_deny_worker_discovery_scope(self):
        for result in self.roundtrip(mail=False):
            self.assertTrue(result["isError"])
            self.assertNotIn("structuredContent", result)
