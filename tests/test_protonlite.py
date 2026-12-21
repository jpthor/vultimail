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
        self.cfg = {"uid": os.getuid() or 1, "token": "a" * 64, "services": list(lite.SERVICES)}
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
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.host = vm.configured_server({"backend": "protonlite", "protonlite": self.cfg})

    def call(self, name, **kwargs):
        return asyncio.run(self.host.call_tool(name, kwargs))[1]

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
        self.assertIn("read_email", {t.name for t in asyncio.run(vm.server.list_tools())})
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
        events = self.call("list_events", start="20260101T000000Z", end="20260103T000000Z")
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
            ("calendar", {"limit": 1, "start": "20260101T000000Z", "end": "20260301T000000Z"}),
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
            json.loads(path.read_text()), {"backend": "protonlite", "protonlite": self.cfg}
        )
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.root / "before-protonlite.json").stat().st_mode & 0o777, 0o600)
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
        path.write_text(json.dumps({"folders": ["INBOX"], "simplelogin": {"token": "local"}}))
        owner.activate_lite(path, self.cfg, [])
        tools = asyncio.run(vm.configured_server(json.loads(path.read_text())).list_tools())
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
        import sys
        import time

        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            path = Path(tmp)
            local = {"uid": os.getuid(), "token": "d" * 64, "services": []}
            owner.save(
                path / "protonlite.json",
                json.dumps(dict(local, account="owner", blocked_senders=[])),
            )
            worker = path / "worker"
            worker.mkdir()
            owner.save(
                worker / "config.json", json.dumps({"backend": "protonlite", "protonlite": local})
            )
            process = subprocess.Popen(
                [
                    os.environ["VULTIMAIL_TEST_LITE_PYTHON"],
                    "-I",
                    "-B",
                    str(root / "tests/lite_sdk_fixture.py"),
                ],
                cwd=tmp,
                env={"HOME": tmp, "PATH": "/usr/bin:/bin"},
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
                        args=["-I", "-B", "-c", script, str(root), str(path / "adapter.sock")],
                        env={"CREDENTIALS_DIRECTORY": str(worker)},
                    )
                    async with stdio_client(params) as streams, ClientSession(*streams) as client:
                        await client.initialize()
                        tools = (await client.list_tools()).tools
                        self.assertEqual(
                            {t.name for t in tools},
                            {"capabilities", "search_emails", "list_unread_emails"},
                        )
                        result = await client.call_tool("list_unread_emails", {})
                        self.assertFalse(result.isError)
                        self.assertEqual(
                            result.structuredContent["messages"][0]["Subject"], "Fixture"
                        )
                        self.assertNotIn("fixture-pass", str(result))
                        self.assertNotIn("new-fixture", str(result))

                asyncio.run(asyncio.wait_for(smoke(), timeout=30))
                saved = json.loads((path / "protonlite-session.json").read_text())
                self.assertEqual(saved["refresh_token"], "new-refresh")
                self.assertEqual(list(worker.iterdir()), [worker / "config.json"])
            finally:
                process.terminate()
                process.wait(timeout=5)


class PrivateSetup(unittest.TestCase):
    def test_setup_local_handoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "lite-venv/bin").mkdir(parents=True)
            (path / "lite-venv/bin/python").touch()
            (path / "protonlite-session.json").touch()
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
                patch("builtins.input", side_effect=["y", "", "y", "1", "y", "Bot"]),
                patch("subprocess.check_output", side_effect=['["@blocked"]', json.dumps(details)]),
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
                patch("builtins.input", side_effect=["y", "n", "n", ""]),
                patch("subprocess.check_output", side_effect=["[]", '{"account":"owner"}']),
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
            self.assertEqual([c.args[0][-1] for c in run.call_args_list], ["stop", "start"])
