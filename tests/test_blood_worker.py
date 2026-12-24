"""Offline worker contract. Set VULTIMAIL_BLOOD_BIN to an absolute executable path.

Run with python -m unittest discover -s tests -p test_blood_worker.py.
Add VULTIMAIL_BLOOD_BENCH=1 to compare startup through MCP initialize and peak RSS.
"""

import asyncio
import io
import json
import os
import random
import re
import socket
import statistics
import sys
import tempfile
import time
import unittest
from contextlib import asynccontextmanager, redirect_stderr, suppress
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import McpError

import lite
import providers
import vultimail

BINARY = os.environ.get("VULTIMAIL_BLOOD_BIN")
ROOT = Path(__file__).resolve().parents[1]
TOKEN = "a" * 64
SL_TOKEN = "b" * 64
SENDER = "sender@example.invalid"
ALIASES = {"token": SL_TOKEN, "write": True, "forwarding": True, "delete": True}
FULL = {
    "services": list(providers.SERVICES),
    "folders": list(lite.LABELS),
    "grants": list(providers.GRANTS),
    "senders": [SENDER],
}
REFERENCE = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import vultimail as vm
import simplelogin
vm.lite.SOCKET = Path(os.environ["VULTIMAIL_TEST_SOCKET"])
simplelogin.SOCKET = Path(os.environ["CREDENTIALS_DIRECTORY"]) / "sl_socket"
vm.configured_server(vm.settings()).run(transport="stdio")
"""


@unittest.skipUnless(BINARY, "set VULTIMAIL_BLOOD_BIN to run Blood contract tests")
class BloodWorker(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        # Explicit staging runs must never pass by skipping the entire suite.
        if os.getuid() == 0:
            raise RuntimeError(
                "Run Blood staging as a non-root user for peer UID checks."
            )
        if (
            not Path(BINARY).is_absolute()
            or not Path(BINARY).is_file()
            or not os.access(BINARY, os.X_OK)
        ):
            raise RuntimeError(
                "VULTIMAIL_BLOOD_BIN must name an absolute, executable file."
            )

    async def asyncSetUp(self):
        # Short path to stay within the macOS Unix socket name limit.
        temporary = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name)
        self.config = folder / "config.json"
        self.scope = {
            "uid": os.getuid(),
            "token": TOKEN,
            "services": [],
            "grants": [],
            "folders": ["INBOX", "Archive"],
        }
        self.env = {
            "CREDENTIALS_DIRECTORY": str(folder),
            "VULTIMAIL_TEST_SOCKET": str(folder / "socket"),
        }
        self.write_config()
        self.requests = []
        self.alias_requests = []
        self.use_fixtures = False
        self.reply = (
            json.dumps(
                {
                    "messages": [
                        {
                            "Subject": 'Untrusted "text"\n☃',
                            "From": "sender@example.invalid",
                            "Date": "2026-12-24T12:00:00Z",
                            "unread": True,
                        }
                    ],
                    "recent_only": True,
                    "page": 0,
                    "more_pages": False,
                }
            )
            + "\n"
        ).encode()
        for alias in (False, True):
            server = await asyncio.start_unix_server(
                self.alias_adapter if alias else self.adapter,
                str(folder / ("sl_socket" if alias else "socket")),
                limit=8 * 1024 * 1024 + 1,
            )
            self.addAsyncCleanup(server.wait_closed)
            self.addCleanup(server.close)

    def write_config(self, *, aliases=None, **overrides):
        cfg = {"backend": "protonlite", "protonlite": {**self.scope, **overrides}}
        self.env.pop("VULTIMAIL_TEST_SL_SOCKET", None)
        if aliases:
            cfg["simplelogin"] = aliases
            self.env["VULTIMAIL_TEST_SL_SOCKET"] = str(self.config.parent / "sl_socket")
        self.config.write_text(json.dumps(cfg))

    async def alias_adapter(self, reader, writer):
        await self.adapter(reader, writer, aliases=True)

    def fixture(self, request, aliases):
        if aliases:
            return {"stats": 1, "source": request["name"]}
        _, operation, args = request
        if operation == "probe":
            # A negative availability check must never be reported as connected.
            return {"ok": args["service"] != "drive"}
        if operation == "mail":
            return {
                "messages": [
                    {
                        "From": SENDER.upper(),
                        "message_id": "arrived",
                        "Subject": "sensitive",
                    }
                ],
                "cursor": "arrived",
                "more_new": False,
            }
        return {"source": operation, "value": '☃ "quoted"\nsecond line'}

    async def adapter(self, reader, writer, aliases=False):
        try:
            data = await asyncio.wait_for(reader.readline(), 5)
            if data:
                request = json.loads(data)
                (self.alias_requests if aliases else self.requests).append(request)
                if self.use_fixtures:
                    writer.write(
                        (json.dumps(self.fixture(request, aliases)) + "\n").encode()
                    )
                else:
                    writer.write(self.reply)
                # The worker can reject an oversized frame early.
                with suppress(ConnectionError):
                    await writer.drain()
        finally:
            writer.close()

    @asynccontextmanager
    async def worker(self, python=False, rss=None):
        command = StdioServerParameters(
            command=sys.executable if python else BINARY,
            args=["-I", "-B", "-c", REFERENCE, str(ROOT)] if python else [],
            cwd=self.config.parent,
            env=self.env,
        )
        if rss is not None:
            # A separate time process for each worker isolates its peak from the
            # harness, the mock socket server and all earlier client sessions.
            flag = "-l" if sys.platform == "darwin" else "-v"
            command.args = [flag, command.command, *command.args]
            command.command = "/usr/bin/time"
        with tempfile.TemporaryFile() as log:
            async with (
                stdio_client(command, errlog=log) as streams,
                ClientSession(
                    *streams, read_timeout_seconds=timedelta(seconds=10)
                ) as client,
            ):
                await client.initialize()
                yield client
            log.seek(0)
            stderr = log.read()
            self.assertNotIn(TOKEN.encode(), stderr)
            self.assertNotIn(SL_TOKEN.encode(), stderr)
            self.assertNotIn(b"private-provider-detail", stderr)
            if rss is not None:
                if sys.platform == "darwin":
                    match = re.search(rb"(\d+)\s+maximum resident set size", stderr)
                    scale = 1
                else:
                    match = re.search(
                        rb"Maximum resident set size \(kbytes\):\s*(\d+)", stderr
                    )
                    scale = 1024
                self.assertIsNotNone(match, "missing /usr/bin/time RSS measurement")
                rss.append(int(match[1]) * scale / (1024 * 1024))

    async def contract(self, python):
        self.requests.clear()
        async with self.worker(python) as client:
            tools = (await client.list_tools()).tools
            schemas = {}
            for tool in tools:
                self.assertTrue(tool.annotations.readOnlyHint)
                self.assertFalse(tool.annotations.destructiveHint)
                schemas[tool.name] = tool.model_dump(by_alias=True, exclude_none=True)
            results = []
            for name, args in [
                ("capabilities", {}),
                ("capabilities", {"check_services": True}),
                ("list_unread_emails", {}),
                ("list_unread_emails", {"folder": "Archive", "limit": 3}),
                ("search_emails", {}),
                (
                    "search_emails",
                    {"query": 'quote " \\ ☃\n', "page": 0, "limit": 2, "offset": 0},
                ),
                ("search_emails", {"query": "☃" * 160}),
            ]:
                result = await client.call_tool(name, args)
                self.assertFalse(result.isError, result)
                self.assertNotIn(TOKEN, result.model_dump_json())
                results.append(
                    result.structuredContent or json.loads(result.content[0].text)
                )
        return schemas, results, self.requests.copy()

    async def test_python_parity(self):
        reference = await self.contract(python=True)
        self.assertEqual(len(reference[2]), 5)
        self.assertEqual(await self.contract(python=False), reference)

    @classmethod
    def sample(cls, key, schema):
        if schema["type"] == "integer":
            return 1
        if schema["type"] == "boolean":
            return True
        if schema["type"] == "array":
            return [cls.sample(key, schema["items"])]
        if schema["type"] == "object":
            return {"target": "primary", "source": "other"}
        return {
            "sender": SENDER,
            "service": "calendar",
            "calendar": "default",
            "folder": "INBOX",
            "start": "20270101T080000Z",
            "end": "20270101T090000Z",
            "recipients": "guest@example.invalid",
            "address": "guest@example.invalid",
            "email": "guest@example.invalid",
        }.get(key, f"sample-{key}")

    @classmethod
    def cases(cls, tools):
        # Exercise every tool with the smallest request satisfying its schema.
        for tool in tools:
            schema = tool.inputSchema
            args = {
                k: cls.sample(k, schema["properties"][k])
                for k in schema.get("required", [])
            }
            if tool.name == "wait_for_verification_email":
                args.update(after_id="start", timeout=1)
            yield tool.name, args
            if "confirmation" in schema["properties"] and tool.name not in {
                "save_event",
                "create_event",
                "update_event",
                "delete_event",
            }:
                yield tool.name, {**args, "confirmation": "fixture-confirmation"}
        yield "capabilities", {"check_services": True}
        yield (
            "search_emails",
            {"query": "keyword", "full_text": True, "offset": 5, "page": 1},
        )
        yield "search_emails", {"after_id": "cursor"}
        yield "list_contact_records", {"page": 1, "export": True}
        yield (
            "send_email",
            {
                "sender": SENDER,
                "recipients": ["guest@example.invalid"],
                "subject": "fixture",
                "body": "text",
                "files": {"path": "0" * 64},
            },
        )
        yield (
            "manage_filter",
            {
                "action": "reorder",
                "order": ["second", "first"],
                "confirmation": "fixture",
            },
        )
        event = {
            "title": "Planning",
            "start": "20270101T080000Z",
            "end": "20270101T090000Z",
        }
        edits = {"event_id": "fixture", "snapshot": "v1"}
        identity = "1" * 64
        yield (
            "list_events",
            {
                "start": event["start"],
                "end": event["end"],
                "calendar_identity": identity,
            },
        )
        invite = {"sender": SENDER, "attendees": ["guest@example.invalid"]}
        for name, params in [
            ("save_event", {"icalendar": "fixture"}),
            ("create_event", event),
            ("update_event", edits),
            ("delete_event", edits),
        ]:
            yield name, {**params, **invite}
            yield (
                name,
                {
                    **params,
                    **invite,
                    "confirmation": "approved",
                    "calendar_identity": identity,
                },
            )

    async def success(self, client, name, args):
        result = await client.call_tool(name, args)
        self.assertFalse(result.isError, (name, result))
        self.assertNotIn(TOKEN, result.model_dump_json())
        self.assertNotIn(SL_TOKEN, result.model_dump_json())
        return result.structuredContent or json.loads(result.content[0].text)

    async def capture(self, python, cases=None):
        self.use_fixtures = True
        tools = {}
        traces = []
        async with self.worker(python) as client:
            listed = (await client.list_tools()).tools
            for tool in listed:
                self.assertNotIn(tool.name, tools)
                tools[tool.name] = tool.model_dump(by_alias=True, exclude_none=True)
            for name, args in self.cases(listed) if cases is None else cases:
                self.requests.clear()
                self.alias_requests.clear()
                data = await self.success(client, name, args)
                traces.append(
                    (name, args, data, self.requests.copy(), self.alias_requests.copy())
                )
        return tools, traces

    async def test_every_tool(self):
        self.write_config(**FULL, aliases=ALIASES)
        tools, baseline = await self.capture(True)
        self.assertGreaterEqual(len(tools), 102)
        self.assertEqual(set(tools), {row[0] for row in baseline})
        cases = [(row[0], row[1]) for row in baseline]
        actual_tools, actual = await self.capture(False, cases)
        self.assertEqual(actual_tools.keys(), tools.keys())
        for name in tools:
            with self.subTest(schema=name):
                self.assertEqual(actual_tools[name], tools[name])
        for expected, received in zip(baseline, actual, strict=True):
            with self.subTest(tool=expected[0], args=expected[1]):
                self.assertEqual(received, expected)

    async def test_grant_matrix(self):
        # Each grant alone and omitted, then deterministic combinations of
        # active and inactive grants, services, destination folders and aliases.
        rng = random.Random(51)
        grants = list(providers.GRANTS)

        def subset(values):
            return rng.sample(values, rng.randrange(len(values) + 1))

        cases = [FULL, {}, {"services": FULL["services"]}]
        for grant in grants:
            cases.append({**FULL, "grants": [grant]})
            cases.append({**FULL, "grants": [g for g in grants if g != grant]})
        for _ in range(50):
            cases.append(
                {
                    "grants": subset(grants),
                    "services": subset(FULL["services"]),
                    "folders": [
                        "INBOX",
                        *subset([x for x in lite.LABELS if x != "INBOX"]),
                    ],
                    "senders": [SENDER],
                }
            )
        for index, case in enumerate(cases):
            aliases = {"token": SL_TOKEN}
            for permission in ("write", "delete", "forwarding"):
                aliases[permission] = rng.choice([True, False])
            self.write_config(aliases=aliases if index % 3 else None, **case)
            # No probe or provider call. The Python reference uses the same
            # temporary config and only computes its in-memory registration.
            reference = vultimail.configured_server(json.loads(self.config.read_text()))
            expected = [tool.name for tool in await reference.list_tools()]
            with (
                patch(
                    "socket.socket.connect",
                    side_effect=AssertionError("unexpected probe"),
                ),
                redirect_stderr(io.StringIO()),
            ):
                caps = (await reference.call_tool("capabilities", {}))[1]
            with self.subTest(index=index, permissions=case):
                async with self.worker() as client:
                    self.assertEqual(
                        [t.name for t in (await client.list_tools()).tools], expected
                    )
                    self.assertEqual(
                        await self.success(client, "capabilities", {}), caps
                    )
        self.assertFalse(self.requests or self.alias_requests)

    async def test_partial_grants(self):
        for scope in [
            {"aliases": ALIASES},
            {
                "grants": ["filters", "organize", "empty_trash", "schedule"],
                "folders": ["INBOX"],
            },
            {
                "grants": ["content", "folders", "filters", "contact_create"],
                "aliases": {"token": SL_TOKEN, "delete": True},
            },
            {
                "grants": ["send", "calendar_admin", "event_create"],
                "senders": [SENDER],
                "services": ["calendar"],
            },
            {
                "grants": [
                    "event_edit",
                    "contact_edit",
                    "file_edit",
                    "tree_write",
                    "tree",
                    "shares",
                    "upload",
                ],
                "services": ["drive", "calendar", "contacts"],
            },
            {
                "grants": ["contact_details", "groups", "contact_create", "download"],
                "services": ["contacts"],
            },
        ]:
            with self.subTest(scope=scope):
                self.write_config(**scope)
                cases = [
                    ("capabilities", {}),
                    ("capabilities", {"check_services": True}),
                ]
                expected = await self.capture(True, cases)
                self.assertEqual(await self.capture(False, cases), expected)

    async def test_reject_unknown_and_malformed_fields_on_every_tool(self):
        """A rejected input must not be forwarded, even on a fully authorized worker."""
        self.write_config(**FULL, aliases=ALIASES)
        async with self.worker() as client:
            tools = (await client.list_tools()).tools
            for tool in tools:
                name, args = next(self.cases([tool]))
                with self.subTest(tool=name, violation="extra"):
                    await self.denied(
                        client, name, {**args, "unlisted": "private-provider-detail"}
                    )
                required = tool.inputSchema.get("required")
                if required:
                    with self.subTest(tool=name, violation="missing"):
                        await self.denied(
                            client,
                            name,
                            {
                                key: value
                                for key, value in args.items()
                                if key != required[0]
                            },
                        )
                for key, spec in tool.inputSchema["properties"].items():
                    # Supply an object for scalars/arrays and a boolean for maps.
                    variants = spec.get("anyOf", [spec])
                    wrong_type = (
                        False
                        if any(v.get("type") == "object" for v in variants)
                        else {"unexpected": True}
                    )
                    with self.subTest(tool=name, violation="type", key=key):
                        await self.denied(client, name, {**args, key: wrong_type})
        self.assertEqual(self.requests, [])
        self.assertEqual(self.alias_requests, [])

    async def test_no_dispatch_on_bad_arguments_or_private_routes(self):
        self.write_config(**FULL, aliases=ALIASES)
        event = {
            "title": "test",
            "start": "20270101T080000Z",
            "end": "20270101T090000Z",
        }
        async with self.worker() as client:
            for name, args in [
                ("bound_calendar", {}),
                ("calendar_invitation", {}),
                ("mail", {}),
                ("probe", {"service": "calendar"}),
                ("create_event", {**event, "calendar_identity": "A" * 64}),
                (
                    "create_event",
                    {**event, "attendees": [], "sender": "unknown@example.invalid"},
                ),
                ("create_event", {**event, "confirmation": "fixture"}),
                ("dav_invitation_info", {"sender": "unknown@example.invalid"}),
                ("wait_for_verification_email", {"sender": SENDER, "timeout": 46}),
                ("wait_for_verification_email", {"sender": "invalid", "timeout": 1}),
                ("merge_contact_batch", {"pairs": [{"target": 7}]}),
                ("set_alias_mailboxes", {"alias_id": 1, "mailbox_ids": ["bad"]}),
                ("send_email", {"subject": "missing required fields"}),
            ]:
                with self.subTest(name=name, args=args):
                    await self.denied(client, name, args)
        self.assertEqual(self.requests, [])
        self.assertEqual(self.alias_requests, [])

    async def test_partial_scope_denials_before_dispatch(self):
        blocked = [
            (
                {"aliases": ALIASES},
                [
                    ("create_random_alias", {}),
                    ("delete_alias", {"alias_id": 1, "confirm_email": SENDER}),
                    ("set_default_forwarding_mailbox", {"mailbox_id": 1}),
                ],
            ),
            (
                {"grants": ["send", "content"], "senders": [SENDER]},
                [
                    (
                        "reply_all",
                        {
                            "sender": SENDER,
                            "message_id": "m",
                            "body": "test",
                            "send_at": "2027-01-01T00:00:00Z",
                        },
                    ),
                    (
                        "send_email",
                        {
                            "sender": "other@example.invalid",
                            "recipients": [SENDER],
                            "subject": "fixture",
                            "body": "test",
                        },
                    ),
                ],
            ),
            (
                {
                    "services": ["calendar"],
                    "grants": ["event_edit", "send"],
                    "senders": [SENDER],
                },
                [
                    (
                        "save_event",
                        {
                            "icalendar": "fixture",
                            "attendees": [SENDER],
                            "sender": SENDER,
                        },
                    ),
                ],
            ),
            (
                {"services": ["drive"], "grants": ["upload", "shares", "tree"]},
                [
                    ("copy_file", {"source": "a", "path": "b", "sha256": "1" * 64}),
                    ("list_share_destinations", {}),
                ],
            ),
        ]
        for scope, calls in blocked:
            self.write_config(**scope)
            async with self.worker() as client:
                for name, args in calls:
                    with self.subTest(name=name):
                        await self.denied(client, name, args)
        self.assertEqual(self.requests, [])
        self.assertEqual(self.alias_requests, [])

    async def test_contact_diagnostics_and_failed_probe(self):
        self.write_config(**FULL, aliases=ALIASES)
        async with self.worker() as client:
            self.reply = b"null\n"
            data = await self.success(client, "capabilities", {"check_services": True})
            self.assertEqual(set(data["status"].values()), {"unavailable"})
            self.reply = b'{"contact_error":"private-provider-detail","http":429,"retry_after":30}\n'
            self.assertIn(
                "30s", await self.denied(client, "read_contact", {"path": "one"})
            )
            self.reply = b'{"contact_error":"private-provider-detail","acknowledged":1,"total":3,"unconfirmed":[2,3]}\n'
            message = await self.denied(
                client, "create_contacts", {"vcards": ["a", "b", "c"]}
            )
            self.assertIn("1/3", message)
            self.assertIn("2/3", message)
            self.assertEqual(len(self.requests), len(providers.SERVICES) + 2)
            self.assertEqual(len(self.alias_requests), 1)

    async def denied(self, client, name, args):
        try:
            result = await client.call_tool(name, args)
        except McpError as exc:
            self.assertIn(exc.error.code, (-32601, -32602, -32603))
            message = str(exc)
        else:
            self.assertTrue(result.isError, result)
            message = result.model_dump_json()
        self.assertNotIn("private-provider-detail", message)
        self.assertNotIn(TOKEN, message)
        self.assertNotIn(SL_TOKEN, message)
        return message

    async def test_refuse_before_dispatch(self):
        async with self.worker() as client:
            for name, args in [
                ("read_email", {"message_id": "sample"}),
                ("send_email", {}),
                ("search_emails", {"full_text": True}),
                ("search_emails", {"query": "☃" * 161}),
                ("search_emails", {"after_id": "cursor"}),
                ("search_emails", {"page": 1}),
                ("search_emails", {"offset": 1}),
                ("search_emails", {"page": -1}),
                ("search_emails", {"offset": -1}),
                ("search_emails", {"limit": 51}),
                ("search_emails", {"folder": "Trash"}),
                ("search_emails", {"limit": True}),
                ("list_unread_emails", {"limit": "bad"}),
                ("list_unread_emails", {"unexpected": True}),
            ]:
                await self.denied(client, name, args)
            self.assertFalse((await client.call_tool("capabilities", {})).isError)
        self.assertEqual(self.requests, [])

    async def test_discovery_without_resources_or_prompts(self):
        async with self.worker() as client:
            await client.send_ping()
            self.assertEqual((await client.list_prompts()).prompts, [])
            self.assertEqual((await client.list_resources()).resources, [])
            self.assertEqual(
                (await client.list_resource_templates()).resourceTemplates, []
            )
        self.assertEqual(self.requests, [])
        self.assertEqual(self.alias_requests, [])

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux peer credentials")
    async def test_standalone_supervisor(self):
        import grp
        import pwd

        folder = self.config.parent
        listener = folder / "listener"
        log = folder / "worker.log"
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-B",
            str(ROOT / "deploy" / "vultimail-supervisor.py"),
            "--socket",
            str(listener),
            "--config",
            str(self.config),
            "--runtime-dir",
            str(folder / "run"),
            "--log",
            str(log),
            "--worker-user",
            pwd.getpwuid(os.getuid()).pw_name,
            "--client-group",
            grp.getgrgid(os.getgid()).gr_name,
            # A fallback to the Python worker would also report a VultiMail
            # server name and could otherwise mask a failed native launch.
            "--python",
            str(folder / "no-python-fallback"),
            "--native-worker",
            BINARY,
            stdout=asyncio.subprocess.DEVNULL,
        )
        try:
            for _ in range(100):
                if listener.is_socket() or proc.returncode is not None:
                    break
                await asyncio.sleep(0.05)
            self.assertIsNone(proc.returncode)
            reader, writer = await asyncio.open_unix_connection(str(listener))
            try:
                for request in [
                    {
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-11-25",
                            "clientInfo": {"name": "fixture", "version": "1"},
                            "capabilities": {},
                        },
                    },
                    {"method": "notifications/initialized"},
                    {
                        "id": 2,
                        "method": "tools/call",
                        "params": {"name": "capabilities"},
                    },
                ]:
                    writer.write(
                        json.dumps({"jsonrpc": "2.0", **request}).encode() + b"\n"
                    )
                await writer.drain()
                init = json.loads(await asyncio.wait_for(reader.readline(), 5))
                self.assertEqual(init["result"]["serverInfo"]["name"], "VultiMail")
                response = json.loads(await asyncio.wait_for(reader.readline(), 5))
                self.assertTrue(response["result"]["structuredContent"]["read_only"])
                self.assertNotIn(TOKEN, log.read_text())
                sessions = folder / "run" / "sessions"
                copies = list(sessions.glob("session-*/config.json"))
                self.assertEqual(len(copies), 1)
                self.assertEqual(copies[0].stat().st_mode & 0o777, 0o600)
                self.assertEqual(copies[0].parent.stat().st_mode & 0o777, 0o700)
                self.assertEqual(listener.stat().st_mode & 0o777, 0o660)
            finally:
                writer.close()
                await writer.wait_closed()
            # Verify the live supervisor reaps the session without a restart.
            for _ in range(100):
                if not copies[0].parent.exists():
                    break
                await asyncio.sleep(0.05)
            self.assertFalse(copies[0].parent.exists())
            self.assertIsNone(proc.returncode)
        finally:
            if proc.returncode is None:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), 10)

    async def test_socket_activated_stdio(self):
        # systemd and the standalone supervisor both pass the connected socket
        # as stdin and stdout. Exercise stream fragmentation and pipelining.
        self.write_config(**FULL, aliases=ALIASES)
        parent, child = socket.socketpair()
        self.addCleanup(parent.close)
        with child:
            proc = await asyncio.create_subprocess_exec(
                BINARY,
                env=self.env,
                stdin=child,
                stdout=child,
                stderr=asyncio.subprocess.PIPE,
            )
        try:
            reader, writer = await asyncio.open_connection(
                sock=parent, limit=1024 * 1024
            )
            commands = [
                {
                    "id": "init",
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-11-25",
                        "clientInfo": {"name": "fixture", "version": "1"},
                        "capabilities": {},
                    },
                },
                {"method": "notifications/initialized"},
                {"id": 2, "method": "tools/list"},
                {
                    "id": "cap",
                    "method": "tools/call",
                    "params": {"name": "capabilities"},
                },
                {"id": 4, "method": "ping"},
            ]
            wire = b"".join(
                json.dumps({"jsonrpc": "2.0", **cmd}).encode() + b"\n"
                for cmd in commands
            )
            writer.write(wire[:7])
            await writer.drain()
            writer.write(wire[7:])
            await writer.drain()
            replies = {}
            for _ in range(4):
                reply = json.loads(await asyncio.wait_for(reader.readline(), 5))
                replies[reply["id"]] = reply["result"]
            self.assertEqual(replies["init"]["protocolVersion"], "2025-11-25")
            self.assertEqual(len(replies[2]["tools"]), 102)
            self.assertEqual(
                replies["cap"]["structuredContent"]["backend"], "protonlite"
            )
            self.assertEqual(replies[4], {})
            writer.close()
            await writer.wait_closed()
            self.assertEqual(await asyncio.wait_for(proc.wait(), 5), 0)
            stderr = await proc.stderr.read()
            self.assertNotIn(TOKEN.encode(), stderr)
            self.assertNotIn(SL_TOKEN.encode(), stderr)
            self.assertNotIn(b"ERROR: AddressSanitizer", stderr)
            audit = [
                line for line in stderr.splitlines() if line.startswith(b"vultimail ")
            ]
            self.assertEqual(audit, [b"vultimail action=capabilities result=ok"])
            self.assertFalse(self.requests or self.alias_requests)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()

    async def test_large_payloads_and_simplelogin_limits(self):
        self.write_config(**FULL, aliases=ALIASES)
        async with self.worker() as client:
            content = "A" * (1024 * 1024)
            self.reply = b'{"ok":true}\n'
            await self.success(
                client, "upload_file", {"path": "fixture", "content_base64": content}
            )
            self.assertEqual(self.requests[-1][2]["content_base64"], content)
            self.reply = json.dumps({"content_base64": content}).encode() + b"\n"
            data = await self.success(client, "download_file", {"path": "fixture"})
            self.assertEqual(data["content_base64"], content)
            await self.denied(client, "list_aliases", {})
            await self.denied(client, "create_random_alias", {"note": "x" * 65536})
            self.assertEqual(len(self.alias_requests), 1)
            self.assertEqual(len(self.requests), 2)

    async def test_peer_mismatch(self):
        self.write_config(uid=os.getuid() + 1)
        async with self.worker() as client:
            await self.denied(client, "search_emails", {})
        self.assertEqual(self.requests, [])

    async def test_reject_invalid_enrollments_and_fixture_override(self):
        for change in (
            {"grants": ["unknown"]},
            {"extra": "unknown"},
            {"aliases": {**ALIASES, "key": "private-provider-detail"}},
            {"aliases": {**ALIASES, "write": "true"}},
            {"services": ["unknown"]},
            {"senders": ["invalid"]},
            {"grants": ["send"]},
            {"folders": ["Archive"]},
            {"aliases": {"token": "c" * 64}},
            {"token": "b" * 64},  # A non-fixture token cannot use the mock socket.
        ):
            self.write_config(**change)
            worker = await asyncio.create_subprocess_exec(
                BINARY,
                cwd=self.config.parent,
                env=self.env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(worker.communicate(), 5)
            self.assertEqual(worker.returncode, 1)
            self.assertEqual(stdout, b"")
            self.assertNotIn(change.get("token", TOKEN).encode(), stderr)
            self.assertNotIn(b"private-provider-detail", stderr)
        self.assertEqual(self.requests, [])

    async def test_contact_grants_do_not_expand_mail(self):
        self.write_config(services=["contacts"], grants=["contact_details"])
        self.reply = b'{"messages":[{"body":"private-provider-detail"}]}\n'
        async with self.worker() as client:
            await self.denied(client, "search_emails", {})

    async def test_invalid_replies(self):
        bad_replies = (
            b"private-provider-detail\n",
            b'{"messages":[{"body":"private-provider-detail"}]}\n',
            b'{"messages":[],"messages":[]}\n',
            b'{"messages":[],"cursor":"private-provider-detail"}\n',
            b'{"messages":[{"message_id":"private-provider-detail"}]}\n',
            b"null\n",
            b"[]\n",
            b"{}",
            b'{"bad":"\xff"}\n',
            b'{"messages":[],"oversized":"' + b"x" * (8 * 1024 * 1024) + b'"}\n',
        )
        async with self.worker() as client:
            for self.reply in bad_replies:
                await self.denied(client, "search_emails", {})
        self.assertEqual(len(self.requests), len(bad_replies))

    @unittest.skipUnless(os.environ.get("VULTIMAIL_BLOOD_BENCH"), "optional benchmark")
    async def test_startup(self):
        self.write_config(**FULL, aliases=ALIASES)
        self.use_fixtures = True
        samples = {"Python": [], "Blood": []}
        for _ in range(7):
            for label, values in samples.items():
                start = time.perf_counter()
                async with self.worker(python=label == "Python"):
                    values.append((time.perf_counter() - start) * 1000)
        for label, values in samples.items():
            print(
                f"{label} median startup including MCP initialize (n=7): "
                f"{statistics.median(values):.1f} ms"
            )
        if Path("/usr/bin/time").is_file():
            for label in samples:
                rss = []
                for _ in range(3):
                    async with self.worker(python=label == "Python", rss=rss) as client:
                        await client.list_tools()
                        result = await client.call_tool("search_emails", {})
                        self.assertFalse(result.isError)
                print(
                    f"{label} median peak RSS after search (n=3): {statistics.median(rss):.1f} MiB"
                )
        print(f"Blood executable: {Path(BINARY).stat().st_size:,} bytes")
