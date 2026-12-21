import asyncio
import base64
import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

import vultimail as vm
from suite import DAV, Denied, binary, condition, relative


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self):
        data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.calls.append((self.command, self.path, self.headers, data))
        if (
            self.headers.get("Authorization")
            != "Basic " + base64.b64encode(b"user:test").decode()
        ):
            self.send_error(401)
            return
        response = b""
        status = 201
        if self.command in ("PROPFIND", "REPORT"):
            status = 207
            name = {"/contacts/": "a.vcf", "/calendar/": "a.ics"}.get(
                self.path, "a.bin"
            )
            response = f"""<multistatus xmlns="DAV:"><response><href>{self.path}</href></response>
<response><href>{self.path}{name}</href><propstat><prop><getetag>"abc"</getetag></prop>
<status>HTTP/1.1 200 OK</status></propstat></response>
<response><href>http://other.example/files/private</href></response></multistatus>""".encode()
        elif self.command == "GET":
            status = 200
            response = b"data"
            if self.path.endswith("redirect"):
                status = 302
        elif self.headers.get("If-Match") == '"stale"':
            status = 412
        self.send_response(status)
        self.send_header("ETag", '"abc"')
        self.end_headers()
        self.wfile.write(response)

    do_REPORT = do_PROPFIND = do_GET = do_PUT = do_DELETE = do_MOVE = do_MKCOL = reply


class Suite(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.http.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown()
        cls.http.server_close()

    def setUp(self):
        self.http.calls = []
        self.cfg = {
            "sha256": "0" * 64,
            "folders": ["INBOX", "Archive", "Drafts"],
            "username": "user",
            "password": "test",
            "smtp": {"from": ["a@example.test"], "port": 1025, "tls": "starttls"},
            "mail_actions": ["send", "draft", "organize", "attachments", "folders"],
            "dav": {
                s: {
                    "url": f"http://127.0.0.1:{self.http.server_port}/{s}/",
                    "username": "user",
                    "password": "test",
                    "write": True,
                    "delete": True,
                }
                for s in ("calendar", "contacts", "drive")
            },
        }
        self.server = FastMCP("test")
        vm.register_mail(self.server, self.cfg)

    def call(self, name, **kw):
        return asyncio.run(self.server.call_tool(name, kw))[1]

    def test_dav(self):
        listing = self.call(
            "list_events", start="20261201T000000Z", end="20261230T000000Z"
        )
        self.assertEqual(["a.ics"], [r["path"] for r in listing["items"]])
        self.assertIn(b"time-range", self.http.calls[-1][-1])
        self.call("search_contacts", query="A&B")
        self.assertIn(b"A&amp;B", self.http.calls[-1][-1])
        self.call(
            "save_contact", path="a.vcf", vcard="BEGIN:VCARD\nUID:a\nFN:Test\nEND:VCARD"
        )
        self.assertEqual(self.http.calls[-1][2]["If-None-Match"], "*")
        self.call(
            "save_event",
            path="a.ics",
            etag='"abc"',
            icalendar="BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:a\nEND:VEVENT\nEND:VCALENDAR",
        )
        self.assertEqual(self.http.calls[-1][2]["If-Match"], '"abc"')
        self.assertEqual(self.call("read_contact", path="a.vcf")["content"], "data")
        self.assertEqual(self.call("read_event", path="a.ics")["etag"], '"abc"')

    def test_files(self):
        payload = self.call("download_file", path="space here.bin")["base64"]
        self.assertEqual(self.http.calls[-1][1], "/drive/space%20here.bin")
        self.call("upload_file", path="new", content_base64=payload)
        self.assertEqual(self.http.calls[-1][-1], b"data")
        self.call("move_file", path="new", destination="sub/next")
        self.assertEqual(self.http.calls[-1][2]["Overwrite"], "F")
        self.call("create_directory", path="sub")
        self.call("delete_resource", service="drive", path="a.bin", etag='"abc"')
        self.assertEqual(self.http.calls[-1][0], "DELETE")
        with self.assertRaises(ToolError):
            self.call("upload_file", path="new", content_base64=payload, etag='"stale"')
        with self.assertRaises(ToolError):
            self.call("download_file", path="redirect")

    def test_validation(self):
        for path in ("../x", "dir/../x", "/x", "%2e%2e", "a//b", "a\\b", "a?x", "a\r"):
            with self.assertRaises(Denied):
                relative(path)
        for tag in ("*", "a", 'W/"b"', '"x"\r\nX'):
            with self.assertRaises(Denied):
                condition(tag)
        with self.assertRaises(Denied):
            binary("!!")
        with self.assertRaises(Denied):
            DAV("drive", {"url": "http://example.org:80"})
        self.cfg["dav"]["drive"]["write"] = False
        with self.assertRaises(ToolError):
            self.call("create_directory", path="sub")
        self.assertFalse(self.http.calls)

    def test_send_and_draft(self):
        params = {
            "sender": "a@example.test",
            "recipients": ["b@example.test"],
            "subject": "Test",
            "body": "Hello",
        }
        with (
            patch.object(vm.smtplib, "SMTP") as smtp,
            patch.object(vm, "connect") as imap,
        ):
            client = smtp.return_value
            with self.assertRaises(ToolError):
                self.call("send_email", **params)
            client.login.assert_not_called()
            with patch.object(vm, "verify_pin"):
                client.send_message.return_value = {}
                self.assertEqual(
                    self.call("send_email", **params)["accepted"], params["recipients"]
                )
                self.assertTrue(client.starttls.called)
                with self.assertRaises(ToolError):
                    self.call("send_email", **{**params, "subject": "Hi\nBcc: test"})
                client.send_message.assert_called_once()
            draft = imap.return_value.__enter__.return_value.append
            draft.return_value = ("OK", [])
            self.call("save_draft", **params)
            self.assertIn(b"Hello", draft.call_args.args[-1])

    def test_tool_permissions(self):
        async def run(directory):
            params = StdioServerParameters(
                command=sys.executable,
                args=["-I", str(Path(vm.__file__))],
                env={"CREDENTIALS_DIRECTORY": directory},
            )
            async with stdio_client(params) as pipes, ClientSession(*pipes) as session:
                await session.initialize()
                tools = {
                    x.name: x.annotations.readOnlyHint
                    for x in (await session.list_tools()).tools
                }
                self.assertTrue(tools["read_contact"])
                self.assertFalse(tools["send_email"])
                self.assertFalse(tools["delete_resource"])
                result = await session.call_tool("capabilities", {})
                self.assertEqual(
                    result.structuredContent["folders"], self.cfg["folders"]
                )
                self.assertNotIn("password", str(result))

        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "config.json").write_text(json.dumps(self.cfg))
            asyncio.run(run(directory))
