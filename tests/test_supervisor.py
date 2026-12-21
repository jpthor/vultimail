import asyncio
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import socket
import socketserver
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from test_connector import MAIL, Bridge

ROOT = Path(__file__).resolve().parents[1]
SUPERVISOR = ROOT / "deploy" / "vultimail-supervisor.py"


def current_user():
    return pwd.getpwuid(os.geteuid()).pw_name


def current_group():
    return grp.getgrgid(os.getegid()).gr_name


class Supervisor(unittest.TestCase):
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
        self.runtime = Path(tempfile.mkdtemp(prefix="vultimail-run-"))
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(self.runtime)], check=False))
        self.socket_path = self.runtime / "vultimail.sock"
        self.config = self.runtime / "config.json"
        self.log = self.runtime / "vultimail.log"
        self.pidfile = self.runtime / "supervisor.pid"
        cfg = dict(username="user", password="fake-secret", sha256=self.pin, tls="starttls",
                   port=self.bridge.server_address[1], folders=["INBOX"], blocked_senders=[])
        self.config.write_text(json.dumps(cfg))
        os.chmod(self.config, 0o600)
        python = sys.executable
        worker = ROOT / "vultimail.py"
        self.proc = subprocess.Popen(
            [sys.executable, "-I", "-B", str(SUPERVISOR),
             "--socket", str(self.socket_path),
             "--config", str(self.config),
             "--runtime-dir", str(self.runtime / "runtime"),
             "--log", str(self.log),
             "--pidfile", str(self.pidfile),
             "--worker-user", current_user(),
             "--client-group", current_group(),
             "--python", python,
             "--worker", str(worker),
             "--max-connections", "4"],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        self.addCleanup(self.stop_supervisor)
        deadline = time.time() + 5
        while time.time() < deadline:
            if self.socket_path.is_socket() and self.pidfile.exists():
                break
            if self.proc.poll() is not None:
                err = self.proc.stderr.read().decode() if self.proc.stderr else ""
                self.fail(f"Supervisor exited early: {err}")
            time.sleep(0.05)
        else:
            self.fail("Supervisor did not create its socket.")

    def stop_supervisor(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        if self.proc.stderr:
            self.proc.stderr.close()

    def connect(self):
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(2)
        client.connect(str(self.socket_path))
        return client

    def test_socket_mode_and_pidfile(self):
        mode = self.socket_path.stat().st_mode
        self.assertTrue(stat.S_ISSOCK(mode))
        self.assertEqual(mode & 0o777, 0o660)
        self.assertEqual(self.pidfile.read_text().strip(), str(self.proc.pid))
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)

    def test_duplicate_start_preserves_listener(self):
        original = self.socket_path.stat()
        duplicate = subprocess.run(self.proc.args, capture_output=True, text=True, timeout=5)
        self.assertNotEqual(duplicate.returncode, 0)
        self.assertIn("already running", duplicate.stderr)
        self.assertEqual(self.pidfile.read_text().strip(), str(self.proc.pid))
        self.assertEqual(self.socket_path.stat().st_ino, original.st_ino)
        with self.connect():
            self.assertIsNone(self.proc.poll())

    def test_mcp_over_socket(self):
        async def exercise():
            params = StdioServerParameters(
                command="socat",
                args=["STDIO", f"UNIX-CONNECT:{self.socket_path}"])
            async with stdio_client(params) as streams, ClientSession(*streams) as session:
                await session.initialize()
                tools = (await session.list_tools()).tools
                self.assertEqual(len(tools), 4)
                self.assertTrue(all(tool.annotations.readOnlyHint for tool in tools))
                result = await session.call_tool("list_unread_emails", {"limit": 1})
                self.assertFalse(result.isError, result.content)
                payload = json.loads(result.content[0].text)
                self.assertEqual("45:12", payload["messages"][0]["id"])
        asyncio.run(exercise())
        self.assertGreaterEqual(self.bridge.logged_in, 1)
        log = self.log.read_text() if self.log.exists() else ""
        self.assertNotIn("fake-secret", log)
        self.assertNotIn("Private subject", log)

    def test_rejects_clients_outside_group(self):
        try:
            grp.getgrnam("root")
        except KeyError:
            self.skipTest("root group is unavailable")
        self.stop_supervisor()
        self.socket_path.unlink(missing_ok=True)
        self.proc = subprocess.Popen(
            [sys.executable, "-I", "-B", str(SUPERVISOR),
             "--socket", str(self.socket_path),
             "--config", str(self.config),
             "--runtime-dir", str(self.runtime / "runtime-deny"),
             "--log", str(self.log),
             "--pidfile", str(self.runtime / "deny.pid"),
             "--worker-user", current_user(),
             "--client-group", "root",
             "--python", sys.executable,
             "--worker", str(ROOT / "vultimail.py")],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        deadline = time.time() + 5
        while time.time() < deadline and not self.socket_path.is_socket():
            time.sleep(0.05)
        if os.geteuid() == 0:
            self.skipTest("root peers are allowed")
        client = self.connect()
        client.sendall(b"hello")
        try:
            data = client.recv(16)
        except ConnectionResetError:
            data = b""
        client.close()
        self.assertEqual(data, b"")
        self.assertEqual(self.bridge.logged_in, 0)

    def test_max_connections(self):
        held = [self.connect() for _ in range(4)]
        self.addCleanup(lambda: [item.close() for item in held])
        time.sleep(0.2)
        extra = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        extra.settimeout(2)
        extra.connect(str(self.socket_path))
        extra.sendall(b"hello")
        try:
            data = extra.recv(16)
        except ConnectionResetError:
            data = b""
        extra.close()
        self.assertEqual(data, b"")

    def test_session_credentials_are_private_copies(self):
        client = self.connect()
        self.addCleanup(client.close)
        sessions = self.runtime / "runtime" / "sessions"
        deadline = time.time() + 5
        copies = []
        while time.time() < deadline:
            copies = list(sessions.glob("session-*/config.json"))
            if copies:
                break
            time.sleep(0.05)
        self.assertTrue(copies)
        copied = json.loads(copies[0].read_text())
        self.assertEqual(copied["username"], "user")
        self.assertEqual(copies[0].stat().st_mode & 0o777, 0o600)
        self.assertEqual(copies[0].parent.stat().st_mode & 0o777, 0o700)
        self.assertNotEqual(copies[0].resolve(), self.config.resolve())
