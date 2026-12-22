"""No live providers. Exercise Vulti's text responses, timeouts and UID-bound pipes."""

import asyncio
from pathlib import Path
import json
import os
import pwd
import socket
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from deploy import enrollment as e
import vulti_source as source


def reply(text):
    return SimpleNamespace(
        isError=False, content=[SimpleNamespace(type="text", text=text)]
    )


class Headless(unittest.TestCase):
    def setUp(self):
        self.ref = dict(id="fixture", username="test@example.invalid", site="proton.me")
        self.key = dict(id="alias-fixture", key="simplelogin", type="API key")
        self.cfg = dict(
            bot=pwd.getpwuid(os.getuid()).pw_name,
            username=self.ref["username"],
            access="metadata",
            senders=[],
            calendars=[],
            drive="",
            contacts=False,
            totp=True,
            vulti=dict(command="/test/agent", proton=self.ref),
        )

    def test_validation(self):
        e.validate_profile(self.cfg)
        for invalid in [
            {"username": "different"},
            {"simplelogin": []},
            {"vulti": dict(self.cfg["vulti"], command="relative")},
            {
                "vulti": dict(
                    self.cfg["vulti"], proton=dict(self.ref, password="secret")
                )
            },
        ]:
            with self.assertRaises(ValueError):
                e.validate_profile(dict(self.cfg, **invalid))
        self.assertNotEqual(
            e.binding(self.cfg), e.binding(dict(self.cfg, contacts=True))
        )

    def test_key_profiles(self):
        full = dict(
            self.cfg,
            access="read-write",
            senders=[self.ref["username"]],
            simplelogin=[],
            vulti=dict(self.cfg["vulti"], simplelogin=self.key),
        )
        e.validate_profile(full)
        alias = dict(
            bot=full["bot"],
            simplelogin=[],
            vulti=dict(command="/test/agent", simplelogin=self.key),
        )
        self.assertEqual(e.alias_profile(full), e.alias_profile(alias))
        for invalid in [
            dict(self.key, type="Private key"),
            dict(self.key, secret="synthetic"),
            dict(self.key, key=" "),
            dict(id="alias-fixture"),
        ]:
            with self.assertRaises(ValueError):
                vulti = dict(alias["vulti"], simplelogin=invalid)
                e.alias_profile(dict(alias, vulti=vulti))
        for invalid in [
            dict(full["vulti"], proton=self.key),
            dict(full["vulti"], simplelogin=dict(self.key, id=self.ref["id"])),
        ]:
            with self.assertRaises(ValueError):
                e.validate_profile(dict(full, vulti=invalid))

    def test_secret_key_approval(self):
        ask = reply(json.dumps(dict(self.key, ask=True)) + "\nA secret key is ask first")
        allowed = reply("Allowed until tomorrow")
        key = dict(self.key, secret="synthetic")
        session = AsyncMock()
        session.call_tool.side_effect = [
            ask, allowed, reply(json.dumps(key) + "\nKeep it in memory only")
        ]
        self.assertEqual(asyncio.run(source.login(session, self.key)), "synthetic")
        first, approval, last = session.call_tool.call_args_list
        self.assertEqual(first.args, ("vulti_get", {"id": self.key["id"]}))
        self.assertEqual(first, last)
        self.assertEqual(approval.args[0], "vulti_need_logins")
        self.assertEqual(approval.args[1]["logins"], [self.key["id"]])
        for bad in [
            dict(key, id="other"), dict(key, key="other"),
            dict(key, type="Private key"), dict(key, ask=True),
            dict(key, secret=""), dict(self.key, password="wrong"), [key],
        ]:
            session.call_tool.side_effect = [ask, allowed, reply(json.dumps(bad))]
            with self.assertRaises(PermissionError):
                asyncio.run(source.login(session, self.key))
        session.call_tool.side_effect = [reply(json.dumps(key))]
        with self.assertRaises(PermissionError):
            asyncio.run(source.login(session, self.ref))

    def test_declined_pending_and_mismatches(self):
        ask = reply(json.dumps([dict(self.ref, ask=True)]) + "\nLogins with ask")
        for sequence in [
            [ask, reply("The owner declined.")],
            [
                reply(
                    json.dumps([dict(self.ref, password="dummy", pending_change=True)])
                )
            ],
            [reply(json.dumps([dict(self.ref, password="dummy", id="wrong")]))],
            [reply(json.dumps([dict(self.ref, password="dummy", site="unexpected")]))],
        ]:
            session = AsyncMock()
            session.call_tool.side_effect = sequence
            with self.assertRaises(PermissionError):
                asyncio.run(source.login(session, self.ref))
            self.assertEqual(session.call_tool.call_count, len(sequence))

    def test_pending_then_allowed(self):
        session = AsyncMock()
        session.call_tool.side_effect = [
            reply(json.dumps([dict(self.ref, ask=True)])),
            reply("Still waiting for the owner (ask 1)."),
            reply("Allowed until tomorrow"),
            reply(json.dumps([dict(self.ref, password="synthetic")])),
        ]
        self.assertEqual(asyncio.run(source.login(session, self.ref)), "synthetic")
        calls = session.call_tool.call_args_list
        self.assertEqual(calls[1], calls[2])
        self.assertEqual(calls[1].args[1]["purpose"], "use")
        self.assertEqual(calls[0].args, ("vulti_get", {"id": "fixture"}))

    def test_expired_or_wrong_code(self):
        for extra in [{"remaining": 0}, {"username": "someone-else"}]:
            session = AsyncMock()
            data = dict(username=self.ref["username"], remaining=20, code="123456")
            data.update(extra)
            session.call_tool.return_value = reply(json.dumps(data))
            with self.assertRaises(PermissionError):
                asyncio.run(source.current_code(session, self.ref))

    def test_real_mcp_stdio_and_duplex_socket(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = Path(tmp) / "agent"
            agent.write_text("""#!/usr/bin/env python3
import sys,json
assert sys.argv[1:]==["mcp"]
for line in sys.stdin:
    request=json.loads(line)
    if "id" not in request: continue
    if request["method"]=="initialize":
        result=dict(protocolVersion="2025-06-18",serverInfo=dict(name="vulti-agent",version="0.1.25"),capabilities={"tools":{}})
    elif request["method"]=="tools/list":
        result=dict(tools=[dict(name=n,inputSchema={"type":"object"}) for n in ["vulti_get","vulti_need_code"]])
    else:
        name=request["params"]["name"]
        args=request["params"]["arguments"]
        if name=="vulti_get" and args=={"id":"alias-fixture"}:
            data=dict(id="alias-fixture",key="simplelogin",type="API key",secret="synthetic-key")
        elif name=="vulti_get":
            assert args=={"id":"fixture"}
            data=[dict(site="proton.me",username="test@example.invalid",id="fixture",password="synthetic")]
        else:
            assert name=="vulti_need_code"
            data=dict(username=args["username"],remaining=15,code="123456")
        result=dict(content=[dict(type="text",text=json.dumps(data))],isError=False)
    print(json.dumps(dict(jsonrpc="2.0",id=request["id"],result=result)),flush=True)
""")
            agent.chmod(0o700)
            self.cfg["vulti"]["command"] = str(agent)

            async def exchange(cfg):
                left, right = socket.socketpair()
                with left, right:

                    async def account():
                        with left.makefile("rb") as stream:
                            line = await asyncio.to_thread(stream.readline)
                            self.assertEqual(
                                line, b"source " + e.binding(cfg) + b"\n"
                            )
                        remote = e.RemoteSource(left)
                        if "access" in cfg:
                            self.assertEqual(
                                await remote.read("proton-password"), "synthetic"
                            )
                            self.assertEqual(await remote.read("proton-totp"), "123456")
                        else:
                            self.assertEqual(
                                await remote.read("simplelogin-api-key"), "synthetic-key"
                            )
                        left.sendall(b"connected\n")

                    await asyncio.gather(account(), e.offer(right, cfg))

            alias = e.alias_profile(dict(
                bot=self.cfg["bot"],
                simplelogin=[],
                vulti=dict(command=str(agent), simplelogin=self.key),
            ))
            for cfg in (self.cfg, alias):
                asyncio.run(asyncio.wait_for(exchange(cfg), 15))

    def test_existing_key_is_not_replaced(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(e.owner, "STATE", Path(tmp)),
            patch.object(e.subprocess, "check_output") as run,
        ):
            (Path(tmp) / "protonlite-recipient").write_text("C" * 40)
            self.assertEqual(e.service_recipient(), "C" * 40)
            run.assert_not_called()

    def test_new_key_gets_private_gpg_home(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(e.owner, "STATE", Path(tmp)),
            patch.object(Path, "home", return_value=Path(tmp)),
            patch.object(e.subprocess, "check_output") as run,
        ):
            run.return_value = "[GNUPG:] KEY_CREATED P " + "C" * 40
            self.assertEqual(e.service_recipient(), "C" * 40)
            self.assertEqual((Path(tmp) / ".gnupg").stat().st_mode & 0o777, 0o700)
