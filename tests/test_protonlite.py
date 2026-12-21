import asyncio
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace as Row
from unittest.mock import Mock, patch

from mcp.server.fastmcp.exceptions import ToolError

import lite
import vultimail as vm
from deploy import owner
from deploy import protonlite_service as service


def message(address, labels=("0",), unread=True):
    return Row(
        sender=Row(address=address),
        time=60,
        labels=labels,
        unread=unread,
        subject="Recent news",
        body="PRIVATE BODY",
        id="private-id",
    )


class Pilot(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        patcher = patch.object(lite, "SOCKET", self.root / "adapter.sock")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cfg = {
            "uid": os.getuid() or 1,
            "token": "a" * 64,
            "services": list(lite.SERVICES),
        }
        self.policy = dict(
            self.cfg,
            blocked_senders=["blocked@example.org", "@blocked.invalid"],
            drive_root="Approved",
            calendar_id="selected",
        )
        self.client = Mock()
        self.client.list_messages.return_value = [message("allowed@example.org")]
        self.client.list_contact_emails.return_value = [
            {"name": "Ana", "email": "ana@example.org", "contact_id": "private-id"}
        ]
        self.client.list_calendars.return_value = [{"ID": "selected"}]
        self.client.list_events.return_value = [
            Row(title="Test", start=10, end=20, full_day=False, description="private")
        ]
        self.client.drive.return_value.list_folder.return_value = [
            {"name": "Test", "type": "file", "size": 4, "id": "private-id"}
        ]
        self.reader = service.Reader(self.client, self.policy)
        self.server = service.Server(str(lite.SOCKET), service.Handler)
        self.server.reader = self.reader
        self.addCleanup(self.server.server_close)
        threading.Thread(
            target=self.server.serve_forever, args=(0.01,), daemon=True
        ).start()
        self.addCleanup(self.server.shutdown)
        self.host = vm.configured_server(
            {"backend": "protonlite", "protonlite": self.cfg}
        )

    def call(self, operation, **kwargs):
        return asyncio.run(self.host.call_tool(operation, kwargs))[1]

    def expanded(self):
        self.cfg.update(
            grants=list(lite.GRANTS),
            folders=list(lite.LABELS),
            senders=["owner@example.org"],
        )
        self.policy.update(self.cfg)
        self.host = vm.configured_server(
            {"backend": "protonlite", "protonlite": self.cfg}
        )

    def test_hybrid_preserves_all_tools_and_rollback(self):
        old = dict(
            folders=list(lite.LABELS),
            sha256="0" * 64,
            blocked_senders=["@blocked.invalid"],
            smtp={"from": ["owner@example.org"]},
            mail_actions=[
                "organize",
                "draft",
                "send",
                "empty_spam",
                "empty_trash",
                "folders",
                "attachments",
            ],
            dav={
                name: dict(
                    write=True,
                    delete=True,
                    attendees=["owner@example.org"],
                    versions_folder="Versions",
                    trash_folder="Bin",
                    delete_directories=True,
                    shares={"team": {"delete": True}},
                    url="http://127.0.0.1:8080/test/",
                )
                for name in lite.SERVICES
            },
            simplelogin=dict(token="b" * 64, write=True, delete=True, forwarding=True),
        )
        self.expanded()
        path = self.root / "config.json"
        with self.assertRaises(SystemExit):
            owner.activate_lite(path, self.cfg, [], hybrid=True)
        owner.save(path, json.dumps(old))
        owner.activate_lite(path, self.cfg, old["blocked_senders"], hybrid=True)
        with patch.dict(os.environ, CREDENTIALS_DIRECTORY=str(self.root)):
            combined = vm.settings()

        def registry(cfg):
            host = vm.FastMCP("test")
            for name in (
                "read_email",
                "read_attachment",
                "search_emails",
                "list_unread_emails",
            ):
                host.add_tool(getattr(vm, name), annotations=vm.SAFE)
            vm.register_mail(host, cfg)
            return host, {
                tool.name: tool.model_dump() for tool in asyncio.run(host.list_tools())
            }

        _, original = registry(old)
        self.host, after = registry(combined)
        self.assertEqual(len(original), 67)
        self.assertEqual(len(after), 98)
        self.assertEqual(
            original,
            {k: v for k, v in after.items() if not k.startswith("protonlite_")},
        )
        self.assertTrue(
            {"empty_trash", "empty_spam", "simplelogin_stats", "send_email"}
            <= original.keys()
        )
        self.assertTrue({"protonlite_" + name for name in lite.TOOLS} <= after.keys())
        self.assertNotIn("protonlite_empty_trash", after)
        self.assertEqual(self.call("capabilities")["backend"], "hybrid")
        self.assertNotIn("b" * 64, str(self.call("protonlite_capabilities")))
        with patch.object(vm, "connect") as bridge:
            self.call("protonlite_search_emails")
            bridge.assert_not_called()
        owner.restore_lite(path, self.cfg["uid"])
        self.assertEqual(json.loads(path.read_text()), old)

    def test_handles_and_moves(self):
        self.expanded()
        token = self.call("search_emails")["messages"][0]["message_id"]
        self.assertNotIn("private-id", token)
        row = message("allowed@example.org")
        row.text = "hello"
        row.attachments = [{"ID": "file", "Name": "t"}]
        self.client.read_message.return_value = row
        self.assertEqual(self.call("read_email", message_id=token)["body"], "hello")
        self.client.get_attachment.return_value = ("t", "text/plain", b"abc")
        self.assertEqual(
            self.call("download_attachment", message_id=token, number=1)["base64"],
            "YWJj",
        )
        self.assertEqual(
            self.client.get_attachment.call_args.kwargs["required_label"], "0"
        )
        self.assertEqual(
            self.call("read_attachment", message_id=token, number=1)["body"], "abc"
        )
        self.client.get_attachment.return_value = (
            "file",
            "application/octet-stream",
            b"x",
        )
        with self.assertRaises(ToolError):
            self.call("read_attachment", message_id=token, number=1)
        self.client.api.get.return_value = {
            "Counts": [{"LabelID": "0", "Total": 3, "Unread": 2}]
        }
        self.assertEqual(
            self.call("list_folders")["folders"][0]["counts"]["UNSEEN"], "2"
        )
        self.client.apply_label.return_value = 1
        self.call("delete_email", message_id=token)
        self.client.apply_label.assert_called_once_with("3", ["private-id"])
        for folder, ident in [
            ("Trash", token),
            ("INBOX", "private-id"),
            ("INBOX", "1:26"),
        ]:
            with self.assertRaises(ToolError):
                self.call("read_email", folder=folder, message_id=ident)
        for changed in [
            message("blocked@example.org"),
            message("a@example.org", ["3"]),
        ]:
            self.client.read_message.return_value = changed
            with self.assertRaises(ToolError):
                self.call("delete_email", message_id=token)
        self.assertEqual(self.client.apply_label.call_count, 1)
        self.assertFalse(self.client.empty_folder.called)

    def test_native_contact_and_calendar(self):
        self.expanded()
        token = self.call("list_contacts")["items"][0]["contact_id"]
        self.client.review_contact.return_value = Row(
            id="private-id",
            name="Ana",
            emails=[],
            phones=[],
            org="",
            title="",
            note="ok",
        )
        self.client.review_contact.return_value = (
            self.client.review_contact.return_value,
            "snapshot",
        )
        self.assertEqual(self.call("get_contact", contact_id=token)["note"], "ok")
        self.call("create_contact", name="Lee", email="lee@example.org")
        self.client.create_contact.assert_called_once_with(
            name="Lee", emails=["lee@example.org"]
        )
        self.client.create_event.return_value = {"id": "event"}
        self.call(
            "create_event",
            title="Review",
            start="20260101T000000Z",
            end="20260101T010000Z",
        )
        self.assertEqual(self.client.create_event.call_args.args, ("selected",))
        self.assertNotIn("attendees", self.client.create_event.call_args.kwargs)

    def test_reviewed_files_and_senders(self):
        self.expanded()
        drive = self.client.drive.return_value
        drive.list_folder.return_value[0]["revision_id"] = "rev"
        drive.download.return_value = ("Test", "text/plain", b"text")
        digest = self.call("download_file", path="Test")["sha256"]
        drive.download.assert_called_once_with(
            "Approved/Test", expected_revision="rev", size_limit=service.MAX_BYTES
        )
        for path in ("Test", "../test", "dir/test", "/foo", "bad\\path"):
            with self.assertRaises(ToolError):
                self.call("upload_file", path=path, content="x")
        drive.upload.assert_not_called()
        self.call("upload_file", path="new", content="x")
        drive.upload.assert_called_once_with("Approved", "new", b"x", "text/plain")
        kwargs = dict(
            sender="owner@example.org",
            recipients=["to@example.org"],
            subject="Reviewed",
            body="Hi",
            files={"Test": digest},
        )
        for change in (
            {"sender": "other@example.org"},
            {"recipients": ["a@example.org\nBcc:b@example.org"]},
            {"files": {"Test": "wrong"}},
        ):
            with self.assertRaises(ToolError):
                self.call("send_email", **dict(kwargs, **change))
        self.call("save_draft", **kwargs)
        self.client.send.assert_not_called()
        self.assertEqual(
            self.client.save_draft.call_args.kwargs["attachments"][0]["data"], b"text"
        )
        self.call("send_email", **kwargs)
        self.client.send.assert_called_once()
        self.policy["grants"] = ["draft"]
        with self.assertRaises(ValueError):
            lite.call(self.cfg, "send_email", **kwargs)
        with self.assertRaises(ValueError):
            lite.call(self.cfg, "save_draft", **kwargs)
        self.client.send.assert_called_once()
        self.client.save_draft.assert_called_once()

    def test_reviewed_updates_and_delete(self):
        self.expanded()
        token = self.call("list_contacts")["items"][0]["contact_id"]
        self.client.review_contact.return_value = (Row(id="private-id"), "v2")
        with self.assertRaises(ToolError):
            self.call("delete_contact", contact_id=token, snapshot="v1")
        self.client.remove_contact.assert_not_called()
        self.call("update_contact", contact_id=token, snapshot="v2", note="Reviewed")
        self.client.update_contact.assert_called_once_with(
            "private-id", expected_snapshot="v2", note="Reviewed"
        )
        self.client.remove_contact.return_value = True
        self.call("delete_contact", contact_id=token, snapshot="v2")
        self.client.remove_contact.assert_called_once_with(
            "private-id", expected_snapshot="v2"
        )

        event = self.client.list_events.return_value[0]
        event.id = "event"
        event.rrule = "FREQ=WEEKLY"
        event.exdates = ()
        event.recurrence_id = None
        event.num_attendees = 0
        event.description = "private"
        event.location = "Test"
        self.client.review_event.return_value = (event, "rev")
        handle = self.call(
            "list_events", start="20260101T000000Z", end="20260103T000000Z"
        )["items"][0]["event_id"]
        snapshot = self.call("get_event", event_id=handle)["snapshot"]
        args = dict(event_id=handle, snapshot=snapshot)
        with self.assertRaises(ToolError):
            self.call("delete_event", **args)
        self.client.delete_event.assert_not_called()
        self.call("update_event", **args, title="Edited")
        self.client.update_event.assert_called_once_with(
            "selected", "event", summary="Edited", expected_snapshot="rev"
        )
        event.rrule = ""
        self.call("delete_event", **args)
        self.client.delete_event.assert_called_once_with(
            "selected", "event", expected_snapshot="rev"
        )

        drive = self.client.drive.return_value
        item = drive.list_folder.return_value[0]
        item.update(link_id="link", revision_id="r1")
        file_id = self.call("list_files")["items"][0]["file_id"]
        self.call("rename_file", path="Test", file_id=file_id, new_name="next")
        drive.rename.assert_called_once_with(
            "Approved/Test", "next", expected_link="link", expected_revision="r1"
        )
        item["revision_id"] = "r2"
        with self.assertRaises(ToolError):
            self.call("trash_file", path="Test", file_id=file_id)
        drive.trash.assert_not_called()
        current = self.call("list_files")["items"][0]["file_id"]
        self.call("trash_file", path="Test", file_id=current)
        drive.trash.assert_called_once_with(
            "Approved/Test", expected_link="link", expected_revision="r2"
        )

    def test_standalone_read_write_discovery(self):
        self.expanded()
        path = self.root / "config.json"
        aliases = dict(write=True, forwarding=True, delete=True, token="a" * 64)
        owner.activate_lite(path, self.cfg, [], aliases=aliases)
        self.host = vm.configured_server(json.loads(path.read_text()))
        tools = {tool.name: tool for tool in asyncio.run(self.host.list_tools())}
        import simplelogin

        self.assertTrue(simplelogin.TOOLS.keys() <= tools.keys())
        self.assertFalse(tools["send_email"].annotations.readOnlyHint)
        self.assertTrue(tools["get_event"].annotations.readOnlyHint)
        caps = self.call("capabilities")
        self.assertFalse(caps["read_only"])
        self.assertTrue(all(p["delete"] for p in caps["service_permissions"].values()))
        owner.restore_lite(path, self.cfg["uid"])
        self.assertFalse(path.exists())

    def test_native_transport(self):
        http = Mock()
        http.request.return_value.status_code = 200
        service.restrict_transport(http, ["draft", "organize"])
        base = "https://mail.proton.me/api/"
        http.request("POST", base + "mail/v4/messages")
        http.request("PUT", base + "mail/v4/messages/label")
        for method, path in (
            ("POST", "mail/v4/messages/id"),
            ("PUT", "mail/v4/messages/delete"),
            ("DELETE", "mail/v4/messages"),
            ("POST", "contacts/v4/contacts"),
        ):
            with self.assertRaises(PermissionError):
                http.request(method, base + path)

    def test_registry_is_separate(self):
        tools = asyncio.run(self.host.list_tools())
        self.assertEqual(
            {t.name for t in tools},
            {
                "list_unread_emails",
                "search_emails",
                "capabilities",
                "list_contacts",
                "search_contacts",
                "list_files",
                "list_events",
            },
        )
        self.assertTrue(all(t.annotations.readOnlyHint for t in tools))
        self.assertIn(
            "read_email", {t.name for t in asyncio.run(vm.server.list_tools())}
        )
        caps = self.call("capabilities")
        self.assertTrue(caps["read_only"])
        self.assertNotIn(self.cfg["token"], str(caps))
        self.assertEqual(self.client.mock_calls, [])

    def test_metadata_only(self):
        self.client.list_messages.return_value += [
            message("blocked@example.org"),
            message("test@BLOCKED.invalid"),
            message("outside@example.org", ["3"]),
            message("seen@example.org", unread=False),
        ]
        rows = self.call("list_unread_emails")["messages"]
        self.assertEqual([r["From"] for r in rows], ["allowed@example.org"])
        self.assertNotIn("PRIVATE BODY", str(rows))
        self.assertNotIn("private-id", str(rows))
        self.assertEqual(self.call("search_emails", query="no match")["messages"], [])
        self.assertNotIn("private-id", str(self.call("search_contacts", query="Ana")))
        self.assertNotIn("private-id", str(self.call("list_files")))
        self.client.drive.return_value.list_folder.assert_called_once_with("Approved")
        events = self.call(
            "list_events", start="20260101T000000Z", end="20260103T000000Z"
        )
        self.assertNotIn("private", str(events))
        self.assertEqual(self.client.list_events.call_args.args, ("selected",))

    def test_scope_at_server(self):
        for op, args in [
            ("send", {}),
            ("delete_permanently", {}),
            ("download", {}),
            ("__class__", {}),
            ("mail", {"folder": "Trash", "unread": True, "limit": 1}),
            ("mail", {"folder": "INBOX", "unread": True, "limit": 51}),
            ("contacts", {"limit": 1, "offset": -1}),
            ("drive", {"limit": 1, "folder": "../outside"}),
            (
                "calendar",
                {"limit": 1, "start": "20260101T000000Z", "end": "20260301T000000Z"},
            ),
            ("calendar", {"limit": 1, "calendar_id": "other"}),
        ]:
            with self.subTest(op=op), self.assertRaises(ValueError):
                lite.call(self.cfg, op, **args)
        self.policy["services"] = []
        with self.assertRaises(ValueError):
            lite.call(self.cfg, "probe", service="drive")
        with self.assertRaises(ToolError):
            self.call("list_contacts")
        self.assertEqual(self.client.mock_calls, [])

    def test_denied_token_or_wrong_peer(self):
        with self.assertRaises(ValueError):
            lite.call(dict(self.cfg, token="b" * 64), "drive", limit=1)
        with self.assertRaises(PermissionError):
            lite.call(dict(self.cfg, uid=self.cfg["uid"] + 1), "drive", limit=1)
        self.assertEqual(self.client.mock_calls, [])

    def test_failure_is_sanitized_and_never_calls_bridge(self):
        self.client.list_contact_emails.side_effect = RuntimeError("private-secret")
        status = self.call("capabilities", check_services=True)["status"]
        self.assertEqual(
            status,
            {
                "contacts": "unavailable",
                "calendar": "connected",
                "drive": "connected",
                "simplelogin": "disabled",
            },
        )
        with self.assertRaises(ToolError) as error:
            self.call("list_contacts")
        self.assertNotIn("private-secret", str(error.exception))
        with (
            patch.object(vm, "connect") as bridge,
            patch.object(lite, "SOCKET", self.root / "absent"),
        ):
            with self.assertRaises(ToolError):
                self.call("list_unread_emails")
            bridge.assert_not_called()

    def test_activation_and_rollback(self):
        path = self.root / "config.json"
        old = {
            "folders": ["INBOX"],
            "password": "bridge-secret",
            "blocked_senders": ["@deny"],
            "simplelogin": {"token": "write-token", "write": True},
        }
        path.write_text(json.dumps(old))
        with self.assertRaises(ValueError):
            owner.activate_lite(path, self.cfg, [])
        owner.activate_lite(path, self.cfg, ["@deny"])
        self.assertEqual(
            json.loads(path.read_text()),
            {"backend": "protonlite", "protonlite": self.cfg},
        )
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(
            (self.root / "before-protonlite.json").stat().st_mode & 0o777, 0o600
        )
        with self.assertRaises(SystemExit):
            owner.activate_lite(path, self.cfg, [])
        owner.restore_lite(path, self.cfg["uid"])
        self.assertEqual(json.loads(path.read_text()), old)

    def test_fresh_install_and_no_default_dav(self):
        path = self.root / "config.json"
        owner.activate_lite(path, dict(self.cfg, services=[]), [])
        with patch.dict(os.environ, CREDENTIALS_DIRECTORY=str(self.root)):
            host = vm.configured_server(vm.settings())
        self.assertEqual(
            {t.name for t in asyncio.run(host.list_tools())},
            {"capabilities", "list_unread_emails", "search_emails"},
        )
        owner.restore_lite(path, self.cfg["uid"])
        self.assertFalse(path.exists())

    def test_read_only_simplelogin(self):
        path = self.root / "config.json"
        path.write_text(
            json.dumps({"folders": ["INBOX"], "simplelogin": {"token": "local"}})
        )
        owner.activate_lite(path, self.cfg, [])
        tools = asyncio.run(
            vm.configured_server(json.loads(path.read_text())).list_tools()
        )
        self.assertIn("list_aliases", {t.name for t in tools})
        self.assertTrue(all(t.annotations.readOnlyHint for t in tools))

    def test_no_existing_inbox_permission(self):
        path = self.root / "config.json"
        path.write_text('{"folders":["Archive"]}')
        with self.assertRaises(SystemExit):
            owner.activate_lite(path, self.cfg, [])

    def test_network_policy(self):
        http = Mock()
        original = http.request
        original.return_value.status_code = 200
        service.restrict_transport(http)
        base = "https://mail.proton.me/api/"
        for method, url in [
            ("DELETE", base + "mail"),
            ("POST", base + "send"),
            ("GET", "https://example.org/"),
            ("PUT", base + "contacts"),
        ]:
            with self.assertRaises(PermissionError):
                http.request(method, url)
        original.assert_not_called()
        http.request("POST", base + "auth/v4/refresh")
        self.assertFalse(original.call_args.kwargs["allow_redirects"])
        self.assertFalse(http.trust_env)
        original.return_value.status_code = 302
        with self.assertRaises(PermissionError):
            http.request("GET", base + "mail")


@unittest.skipUnless(
    os.environ.get("VULTIMAIL_TEST_LITE_PYTHON"), "Separate SDK environment required"
)
class SDKIntegration(unittest.TestCase):
    def test_private_process_through_stdio(self):
        import subprocess
        import shutil
        import sys
        import time

        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            path = Path(tmp)
            env = {
                "HOME": tmp,
                "PATH": os.environ["PATH"],
                "GNUPGHOME": str(path / "gnupg"),
            }
            if shutil.which("gpg"):
                (path / "gnupg").mkdir(mode=0o700)
                subprocess.run(
                    [
                        "gpg",
                        "--batch",
                        "--passphrase",
                        "",
                        "--quick-generate-key",
                        "Test <test@example.invalid>",
                        "rsa2048",
                        "encrypt",
                        "1d",
                    ],
                    env=env,
                    check=True,
                    capture_output=True,
                )
                keys = subprocess.check_output(
                    ["gpg", "--with-colons", "--list-keys"], env=env, text=True
                )
                fpr = next(
                    line.split(":")[9]
                    for line in keys.splitlines()
                    if line.startswith("fpr:")
                )
                owner.save(path / "protonlite-recipient", fpr)
            local = {
                "uid": os.getuid(),
                "token": "d" * 64,
                "services": [],
                "grants": ["organize"],
                "folders": ["INBOX", "Trash"],
            }
            owner.save(
                path / "protonlite.json",
                json.dumps(dict(local, account="owner", blocked_senders=[])),
            )
            worker = path / "worker"
            worker.mkdir()
            owner.save(
                worker / "config.json",
                json.dumps({"backend": "protonlite", "protonlite": local}),
            )
            process = subprocess.Popen(
                [
                    os.environ["VULTIMAIL_TEST_LITE_PYTHON"],
                    "-I",
                    "-B",
                    str(root / "tests/lite_sdk_fixture.py"),
                ],
                cwd=tmp,
                env=env,
            )
            try:
                for _ in range(100):
                    if (path / "adapter.sock").exists() or process.poll() is not None:
                        break
                    time.sleep(0.05)
                self.assertIsNone(process.poll())
                script = (
                    "import sys,runpy;from pathlib import Path;sys.path.insert(0,sys.argv[1]);"
                    "import lite;lite.SOCKET=Path(sys.argv[2]);"
                    "runpy.run_module('vultimail',run_name='__main__')"
                )

                async def smoke():
                    params = StdioServerParameters(
                        command=sys.executable,
                        args=[
                            "-I",
                            "-B",
                            "-c",
                            script,
                            str(root),
                            str(path / "adapter.sock"),
                        ],
                        env={"CREDENTIALS_DIRECTORY": str(worker)},
                    )
                    async with (
                        stdio_client(params) as streams,
                        ClientSession(*streams) as client,
                    ):
                        await client.initialize()
                        tools = (await client.list_tools()).tools
                        self.assertEqual(
                            {t.name for t in tools},
                            {
                                "capabilities",
                                "search_emails",
                                "list_unread_emails",
                                "organize_email",
                                "delete_email",
                            },
                        )
                        result = await client.call_tool("list_unread_emails", {})
                        self.assertFalse(result.isError)
                        self.assertEqual(
                            result.structuredContent["messages"][0]["Subject"],
                            "Fixture",
                        )
                        self.assertNotIn("fixture-pass", str(result))
                        self.assertNotIn("new-fixture", str(result))
                        token = result.structuredContent["messages"][0]["message_id"]
                        moved = await client.call_tool(
                            "delete_email", {"message_id": token, "folder": "INBOX"}
                        )
                        self.assertFalse(moved.isError)
                        self.assertTrue(moved.structuredContent["accepted"])

                asyncio.run(asyncio.wait_for(smoke(), timeout=30))
                if shutil.which("gpg"):
                    encrypted = path / lite.session_name(fpr)
                    self.assertFalse((path / "protonlite-session.json").exists())
                    self.assertNotIn(b"fixture-pass", encrypted.read_bytes())
                    saved = json.loads(
                        subprocess.check_output(
                            ["gpg", "--batch", "--decrypt", str(encrypted)], env=env
                        )
                    )
                else:
                    saved = json.loads((path / "protonlite-session.json").read_text())
                self.assertEqual(saved["refresh_token"], "new-refresh")
                self.assertEqual(list(worker.iterdir()), [worker / "config.json"])
            finally:
                process.terminate()
                process.wait(timeout=5)


class PrivateSetup(unittest.TestCase):
    def test_read_write_setup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "lite-venv/bin").mkdir(parents=True)
            (path / "lite-venv/bin/python").touch()
            details = {
                "account": "fixture-account",
                "calendars": [{"id": "id", "name": "Test"}],
            }
            with (
                patch.object(owner, "BASE", path),
                patch.object(owner, "STATE", path),
                patch.object(owner, "stop_lite"),
                patch.object(owner, "start"),
                patch.object(owner, "run") as run,
                patch.object(lite, "call"),
                patch("socket.socket"),
                patch(
                    "builtins.input",
                    side_effect=[
                        "y",
                        "A" * 40,
                        "y",
                        "1",
                        "y",
                        "Test",
                        "owner@example.org",
                        "n",
                    ],
                ),
                patch(
                    "subprocess.check_output",
                    side_effect=[json.dumps([[], False]), json.dumps(details)],
                ),
            ):
                owner.setup_lite("--protonlite-rw")
            local, _ = json.loads(run.call_args.kwargs["input"])
            self.assertEqual(set(local["grants"]), set(lite.GRANTS))
            self.assertEqual(local["folders"], list(lite.LABELS))
            self.assertEqual(local["senders"], ["owner@example.org"])
            self.assertIn("--activate-lite", run.call_args.args)
            self.assertIn(lite.session_name("A" * 40), str(run.call_args_list))

    def test_setup_local_handoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "lite-venv/bin").mkdir(parents=True)
            (path / "lite-venv/bin/python").touch()
            (path / lite.session_name("A" * 40)).touch()
            details = {
                "account": "fixture-account",
                "calendars": [{"id": "chosen", "name": "Team"}],
            }
            with (
                patch.object(owner, "BASE", path),
                patch.object(owner, "STATE", path),
                patch.object(owner, "stop_lite"),
                patch.object(owner, "start"),
                patch.object(owner, "run") as run,
                patch.object(lite, "call") as call,
                patch("socket.socket"),
                patch(
                    "builtins.input",
                    side_effect=["y", "A" * 40, "", "y", "1", "y", "Bot"],
                ),
                patch(
                    "subprocess.check_output",
                    side_effect=['["@blocked"]', json.dumps(details)],
                ),
            ):
                owner.setup_lite()
            policy = json.loads((path / "protonlite.json").read_text())
            self.assertEqual(policy["calendar_id"], "chosen")
            self.assertEqual(policy["drive_root"], "Bot")
            self.assertEqual(policy["account"], "fixture-account")
            self.assertEqual(call.call_count, 4)
            local, blocked = json.loads(run.call_args.kwargs["input"])
            self.assertEqual(blocked, ["@blocked"])
            self.assertEqual(set(local), {"token", "services", "uid"})
            self.assertEqual(local["services"], ["calendar", "contacts", "drive"])
            self.assertNotIn("fixture-account", str(run.call_args_list))

    def test_failed_probe_leaves_config_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "lite-venv/bin").mkdir(parents=True)
            (path / "lite-venv/bin/python").touch()
            with (
                patch.object(owner, "BASE", path),
                patch.object(owner, "STATE", path),
                patch.object(owner, "stop_lite") as stop,
                patch.object(owner, "start"),
                patch.object(owner, "run") as run,
                patch.object(lite, "call", side_effect=ValueError),
                patch("socket.socket"),
                patch("builtins.input", side_effect=["y", "B" * 40, "n", "n", ""]),
                patch(
                    "subprocess.check_output", side_effect=["[]", '{"account":"owner"}']
                ),
                self.assertRaises(ValueError),
            ):
                owner.setup_lite()
            self.assertFalse((path / "protonlite.json").exists())
            self.assertNotIn("--activate-lite", str(run.call_args_list))
            self.assertEqual(stop.call_count, 2)

    def test_listener_restarts_after_switch_error(self):
        with patch("subprocess.run") as run:
            run.return_value.returncode = 0
            with self.assertRaises(ValueError):
                owner.switch_config(Mock(side_effect=ValueError))
            self.assertEqual(
                [c.args[0][-1] for c in run.call_args_list], ["stop", "start"]
            )
