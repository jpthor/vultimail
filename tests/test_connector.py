import asyncio
import hashlib
import json
import os
from pathlib import Path
import socketserver
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import vultimail as vm

HEADER = b"From: Alice <alice@example.test>\r\nSubject: Private subject\r\n\r\n"
MAIL = HEADER[:-2] + b"""Content-Type: multipart/mixed; boundary=xx

--xx
Content-Type: text/html

<html><head><title>hidden</title></head><script>secret</script><p>Hello</p></html>
--xx
Content-Type: text/calendar; name=meet.ics

BEGIN:VCALENDAR
END:VCALENDAR
--xx
Content-Type: application/octet-stream; name=file.bin

abc
--xx--
"""


class Bridge(socketserver.StreamRequestHandler):
    def finish(self):
        super().finish()
        self.connection.close()

    def handle(self):
        def send(data):
            self.wfile.write(data + b"\r\n")
        send(b"* OK fake")
        while line := self.rfile.readline():
            tag, command = line.rstrip().split(b" ", 1)
            self.server.commands.append(command.split()[0])
            if command == b"CAPABILITY":
                send(b"* CAPABILITY IMAP4rev1 STARTTLS")
            elif command == b"STARTTLS":
                send(tag + b" OK upgrade")
                self.connection = self.server.ctx.wrap_socket(self.connection, server_side=True)
                self.rfile = self.connection.makefile("rb")
                self.wfile = self.connection.makefile("wb", buffering=0)
                continue
            elif command.startswith(b"LOGIN "):
                self.server.logged_in += 1
            elif command == b'EXAMINE "INBOX"':
                send(b"* 1 EXISTS")
                send(b"* OK [UIDVALIDITY 45] ok")
                send(b"* OK [UIDNEXT 13] ok")
            elif command.startswith(b"UID SEARCH "):
                send(b"* SEARCH 12")
            elif command == b"UID FETCH 12 (RFC822.SIZE)":
                send(b"* 1 FETCH (UID 12 RFC822.SIZE %d)" % self.server.size)
            elif command.startswith(b"UID FETCH 12 (BODY.PEEK["):
                data = HEADER if b"HEADER" in command else MAIL
                send(b"* 1 FETCH (UID 12 BODY[] {%d}" % len(data))
                send(data + b")")
            elif command == b"LOGOUT":
                send(b"* BYE closed")
                return
            else:
                send(tag + b" BAD forbidden")
                continue
            send(tag + b" OK done")


class Connector(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.path = Path(cls.temp.name)
        cert, key = cls.path / "cert.pem", cls.path / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                        "-keyout", key, "-out", cert, "-days", "1", "-subj", "/CN=test"],
                       check=True, stderr=subprocess.DEVNULL)
        cls.bridge = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Bridge)
        cls.bridge.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        cls.bridge.ctx.load_cert_chain(cert, key)
        cls.pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
        threading.Thread(target=cls.bridge.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.bridge.shutdown()
        cls.bridge.server_close()
        cls.temp.cleanup()

    def setUp(self):
        self.bridge.logged_in = 0
        self.bridge.commands = []
        self.bridge.size = len(MAIL)
        self.cfg = dict(username="user", password="fake-secret", sha256=self.pin, tls="starttls",
                        port=self.bridge.server_address[1], folders=["INBOX"], blocked_senders=[])
        self.save()
        env = patch.dict(os.environ, CREDENTIALS_DIRECTORY=str(self.path))
        env.start()
        self.addCleanup(env.stop)

    def save(self):
        (self.path / "config.json").write_text(json.dumps(self.cfg))

    def test_setup(self):
        import configure
        with patch.object(configure, "Path", return_value=self.path) as paths, \
                patch("getpass.getpass", return_value="fake-secret"), \
                patch("builtins.input", side_effect=["y", str(self.path/"cert.pem"),
                                                   str(self.bridge.server_address[1]), "", "user"]):
            paths.side_effect = lambda name: self.path if name == "/etc/vultimail" else Path(name)
            old = os.umask(0o077)
            try:
                configure.configure()
            finally:
                os.umask(old)
        self.assertEqual(vm.settings(), self.cfg)
        self.assertEqual((self.path/"config.json").stat().st_mode & 0o777, 0o600)

    def test_pin_before_login(self):
        self.cfg["sha256"] = "0" * 64
        self.save()
        with self.assertRaisesRegex(vm.Refused, "certificate"):
            vm.list_unread_emails()
        self.assertEqual(0, self.bridge.logged_in)

    def test_policy(self):
        self.cfg["blocked_senders"] = ["@example.test"]
        self.save()
        self.assertFalse(vm.list_unread_emails()["messages"])
        for fn in (lambda: vm.read_email("45:12"), lambda: vm.read_attachment("45:12", 1),
                   lambda: vm.search_emails(folder="Sent"), lambda: vm.search_emails("x\r\nSTORE"),
                   lambda: vm.read_email("45:1,*"), lambda: vm.read_email("44:12")):
            with self.assertRaises(vm.Refused):
                fn()

    def test_limits(self):
        with self.assertRaises(vm.Refused):
            vm.read_attachment("45:12", 2)
        self.bridge.size = vm.MAX_BYTES + 1
        with self.assertRaises(vm.Refused):
            vm.read_email("45:12")

    def test_arrival_no_code_or_subject(self):
        server = vm.FastMCP("test")
        vm.register_mail(server, self.cfg)
        async def exercise():
            async def call(**kw):
                blocks, raw = await server.call_tool("wait_for_verification_email", dict(timeout=0, **kw))
                self.assertNotIn("654321", str(blocks) + str(raw))
                self.assertNotIn("Subject", str(raw))
                return raw
            result = await call(sender="alice@example.test")
            self.assertFalse(result["arrived"])
            self.assertEqual(result["cursor"], "45:12")
            self.assertFalse((await call(sender="else@example.test", after_id="45:11"))["arrived"])
            self.assertTrue((await call(sender="alice@example.test", after_id="45:11"))["arrived"])
        with patch(__name__+".HEADER", HEADER.replace(b"Private subject", b"Verification code 654321")):
            asyncio.run(exercise())

    def test_stdio(self):
        async def exercise():
            params = StdioServerParameters(command=sys.executable, args=["-I", str(Path(vm.__file__))],
                                           env={"CREDENTIALS_DIRECTORY": str(self.path)})
            with (self.path / "audit").open("w") as log:
                async with stdio_client(params, errlog=log) as streams, ClientSession(*streams) as session:
                    await session.initialize()
                    tools = (await session.list_tools()).tools
                    self.assertEqual(len(tools), 7)
                    self.assertTrue(all(t.annotations.readOnlyHint for t in tools))

                    async def call(tool, **args):
                        response = await session.call_tool(tool, args)
                        self.assertFalse(response.isError, response.content)
                        return json.loads(response.content[0].text)

                    result = await call("list_unread_emails")
                    self.assertEqual("45:12", result["messages"][0]["id"])
                    self.assertFalse((await call("search_emails", after_id=result["cursor"]))["messages"])
                    self.assertTrue((await call("search_emails", query='a "quote"'))["messages"])
                    msg = await call("read_email", message_id="45:12")
                    self.assertEqual("Hello", msg["text"])
                    self.assertEqual(len(msg["attachments"]), 2)
                    att = await call("read_attachment", message_id="45:12", number=1)
                    self.assertIn("BEGIN:VCALENDAR", att["text"])
            audit = (self.path / "audit").read_text()
            self.assertIn("action=read result=ok", audit)
            for private in ("Private subject", "alice@", "fake-secret", "Hello"):
                self.assertNotIn(private, audit)
        asyncio.run(exercise())
