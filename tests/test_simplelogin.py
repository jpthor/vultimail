import asyncio
import json
from pathlib import Path
import sys
import socketserver
import tempfile
import threading
import unittest
from unittest.mock import patch

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

import simplelogin as sl
import vultimail
from deploy import owner

# Exercise the source distribution without adding the SDK to the worker environment.
(wheel,) = (Path(__file__).resolve().parents[1] / "vendor").glob("protonlite-*.whl")
with patch.object(sys, "path", [str(wheel), *sys.path]):
    from protonlite_provider import simplelogin as alias_api


class SimpleLoginTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.enter_patch(patch.object(sl, "SOCKET", self.path / "s"))
        self.local = {"token": "x" * 40, "write": False, "forwarding": False, "delete": False}
        self.server = socketserver.UnixStreamServer(str(sl.SOCKET), sl.Handler)
        self.server.config = dict(self.local, key="private-api-key")
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.requests = []
        self.responses = []
        client = httpx.Client
        self.enter_patch(patch.object(httpx, "Client", side_effect=lambda **kw:
            client(transport=httpx.MockTransport(self.respond), **kw)))

    def enter_patch(self, obj):
        result = obj.start()
        self.addCleanup(obj.stop)
        return result

    def respond(self, request):
        self.requests.append(request)
        return httpx.Response(200, json=self.responses.pop(0))

    def host(self):
        host = FastMCP("test")
        vultimail.register_mail(host, {"folders": ["INBOX"], "simplelogin": self.local})
        return host

    def call(self, name, **args):
        return asyncio.run(self.host().call_tool(name, args))[1]

    def enable(self, key):
        self.local[key] = self.server.config[key] = True

    def test_read_only_and_health(self):
        tools = {t.name: t for t in asyncio.run(self.host().list_tools())}
        for name, perm in sl.TOOLS.items():
            self.assertEqual(name in tools, perm == "read")
        self.responses.append(dict.fromkeys(alias_api.STATS, 2))
        result = self.call("capabilities", check_services=True)
        self.assertEqual(result["status"]["simplelogin"], "connected")
        self.assertNotIn(self.local["token"], str(result))
        self.assertNotIn("private-api-key", str(result))
        self.assertEqual(self.requests[0].headers["Authentication"], "private-api-key")
        self.assertEqual(str(self.requests[0].url), "https://app.simplelogin.io/api/stats")

    def test_search_and_reverse(self):
        self.responses.extend([{"aliases": [{"id": 4, "nb_block": 9}]},
                               {"reverse_alias_address": "reply@example.org"}])
        self.assertEqual(self.call("list_aliases", query="shop", page=1)["aliases"][0]["id"], 4)
        self.assertEqual(self.requests[0].url.params["page_id"], "1")
        self.assertEqual(json.loads(self.requests[0].content), {"query": "shop"})
        self.enable("write")
        self.assertEqual(self.call("create_reverse_alias", alias_id=4, contact="a@example.org")
                         ["reverse_alias_address"], "reply@example.org")

    def test_token_permissions_and_sanitized_failure(self):
        self.local["write"] = True
        with self.assertRaises(ToolError):
            self.call("create_random_alias")
        with self.assertRaises(sl.Denied):
            sl.call({"token": "wrong"}, "simplelogin_stats", {})
        self.assertFalse(self.requests)
        self.responses.append({"aliases": [{"note": "private-api-key"}]})
        with self.assertRaises(ToolError) as err:
            self.call("list_aliases")
        self.assertNotIn("private-api-key", str(err.exception))

    def test_custom_destination_requires_permission_and_verification(self):
        self.enable("write")
        args = dict(prefix="abc", signed_suffix="signed", mailbox_ids=[2])
        self.responses.extend([{"mailboxes": [{"id": 1, "default": True}]},
                               {"mailboxes": [{"id": 2, "verified": False}]},
                               {"mailboxes": [{"id": 2, "verified": True}]}, {"id": 7}])
        with self.assertRaises(ToolError):
            self.call("create_custom_alias", **args)
        self.enable("forwarding")
        with self.assertRaises(ToolError):
            self.call("create_custom_alias", **args)
        self.assertEqual(self.call("create_custom_alias", **args)["id"], 7)
        self.assertEqual([r.method for r in self.requests], ["GET", "GET", "GET", "POST"])

    def test_toggle_and_exact_deletion(self):
        self.enable("write")
        self.responses.extend([{"enabled": True}, {"enabled": True}, {"enabled": False},
                               {"email": "a@example.org"}, {"email": "a@example.org"},
                               {"deleted": True}])
        for desired in [True, False]:
            self.assertEqual(self.call("set_alias_enabled", alias_id=4, enabled=desired)["enabled"], desired)
        self.enable("delete")
        with self.assertRaises(ToolError):
            self.call("delete_alias", alias_id=4, confirm_email="wrong@example.org")
        self.assertTrue(self.call("delete_alias", alias_id=4, confirm_email="a@example.org")["deleted"])
        self.assertEqual([r.method for r in self.requests], ["GET", "GET", "POST", "GET", "GET", "DELETE"])

    def test_owner_merge_excludes_api_key_and_preserves_mail(self):
        path = self.path / "config.json"
        path.write_text('{"folders":["INBOX"],"dav":{"calendar":{}}}')
        owner.save_simplelogin(path, self.local)
        with self.assertRaises(ValueError):
            owner.save_simplelogin(path, self.server.config)
        data = json.loads(path.read_text())
        self.assertEqual(data["simplelogin"], self.local)
        self.assertEqual(data["folders"], ["INBOX"])
        self.assertIn("calendar", data["dav"])
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    @patch.object(owner, "configure_simplelogin")
    @patch.object(owner, "setup_dav")
    @patch.object(owner, "run")
    @patch("subprocess.run")
    @patch("builtins.input", return_value="")
    def test_one_owner_flow(self, prompt, process, run, dav, simple):
        process.return_value.returncode = 1
        with patch.object(owner, "STATE", self.path):
            owner.setup()
        self.assertIn("/usr/local/bin/vultimail-login", run.call_args_list[1].args)
        run.assert_any_call("sudo", "/usr/local/bin/vultimail-configure")
        dav.assert_called_once()
        simple.assert_called_once()

    def test_resume_saved_services_without_authentication(self):
        for name in ("managed-bridge", "carbonate.secret", "htpasswd", "simplelogin.json"):
            (self.path / name).touch()
        with (patch.object(owner, "STATE", self.path),
              patch.object(owner.sys, "argv", ["vultimail-setup", "--start"]),
              patch.object(owner.os, "umask"),
              patch.object(owner.os, "geteuid", return_value=1000),
              patch.object(owner.grp, "getgrnam") as group,
              patch.object(owner, "start") as start,
              patch.object(owner, "run") as run,
              patch("subprocess.run") as process,
              patch("getpass.getpass", side_effect=AssertionError),
              patch("builtins.input", side_effect=AssertionError)):
            group.return_value.gr_gid = -1
            process.return_value.returncode = 1
            owner.main()
            run.assert_called_once_with("tmux", "-L", "vultimail", "new-session", "-d",
                                        "-s", "bridge", "/usr/local/bin/vultimail-login", "--bridge")
            start.assert_called_once_with(names=["carbonate", "drive", "simplelogin"])

    def test_saved_simplelogin_setup_keeps_key_out_of_worker(self):
        owner.save(self.path / "simplelogin.json", json.dumps(self.server.config))
        self.responses.extend([dict.fromkeys(alias_api.STATS, 0)] * 2)
        with (patch.object(owner, "STATE", self.path),
              patch.object(owner, "start") as start,
              patch.object(owner, "run") as run,
              patch("getpass.getpass", side_effect=AssertionError),
              patch("builtins.input", return_value="")):
            owner.configure_simplelogin()
            start.assert_called_once_with(restart=True, names=("simplelogin",))
            self.assertEqual(json.loads(run.call_args.kwargs["input"]), self.local)
            self.assertNotIn("private-api-key", str(run.call_args_list))

    def test_forwarding_management(self):
        self.enable("forwarding")
        mailbox = {"id": 3, "email": "dest@example.org", "verified": True}
        self.responses.extend([dict(mailbox, verified=False), {"mailboxes": [mailbox]},
                               {"updated": True}, {"mailboxes": [mailbox]},
                               {"mailboxes": [mailbox]}, {"updated": True}])
        self.assertFalse(self.call("add_forwarding_mailbox", email=mailbox["email"])["verified"])
        self.assertEqual(self.call("set_alias_mailboxes", alias_id=7, mailbox_ids=[3])
                         ["mailboxes"], [mailbox])
        self.assertTrue(self.call("set_default_forwarding_mailbox", mailbox_id=3)["default"])
        self.assertEqual([r.method for r in self.requests],
                         ["POST", "GET", "PATCH", "GET", "GET", "PUT"])
