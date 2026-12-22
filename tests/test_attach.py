"""Synthetic SimpleLogin attachment, including the full single-use socket exchange."""

import asyncio
import io
import json
import os
import pwd
import socket
import tempfile
import threading
import time
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch, AsyncMock

from deploy import enrollment as e
import vulti_source


class Attachment(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for obj, key, val in [
            (e.owner, "STATE", root),
            (e, "SOCKET", root / "sock"),
            (e, "PROFILE", root / "agent.json"),
        ]:
            mock = patch.object(obj, key, val)
            mock.start()
            self.addCleanup(mock.stop)
        self.local = dict(
            uid=os.getuid(), token="b" * 64, grants=["content"], services=[]
        )
        self.policy = dict(
            self.local,
            user_id="existing",
            blocked_senders=["@example.test"],
            simplelogin=False,
        )
        self.path = root / "protonlite.json"
        self.path.write_text(json.dumps(self.policy))
        self.alias = root / "simplelogin.json"
        self.config = root / "config.json"
        self.config.write_text(
            json.dumps(dict(backend="protonlite", protonlite=self.local))
        )
        self.raw = dict(
            bot=pwd.getpwuid(os.getuid()).pw_name,
            simplelogin=["write"],
            vulti=dict(
                command="/mock/vulti",
                simplelogin=dict(
                    id="alias", site="simplelogin.io", username="owner@example.test"
                ),
            ),
        )
        self.cfg = e.alias_profile(self.raw)
        self.approved = e.binding(self.policy).decode()

        def admin(*args, input, text):
            self.assertEqual(
                args,
                ("sudo", "-n", "/usr/local/bin/vultimail-setup", "--save-simplelogin"),
            )
            self.assertNotIn("synthetic-key", input)
            request = json.loads(input)
            e.owner.check_attachment(self.config, request["expected"], os.getuid())
            if request["attach"] is not None:
                e.owner.save_simplelogin(
                    self.config, request["attach"], os.getuid(), request["expected"]
                )

        mock = patch.object(e.owner, "run", side_effect=admin)
        self.admin = mock.start()
        self.addCleanup(mock.stop)

    def test_minimal_and_full_profile(self):
        full = dict(
            self.raw,
            access="read-write",
            contacts=False,
            drive="",
            calendars=[],
            senders=["owner@example.test"],
            username="owner@example.test",
            totp=True,
            vulti=dict(
                self.raw["vulti"],
                proton=dict(
                    site="proton.me", id="other", username="owner@example.test"
                ),
            ),
        )
        self.assertEqual(e.alias_profile(full), self.cfg)
        for cfg in [
            dict(full, access="metadata", senders=[]),
            dict(self.raw, simplelogin=["send"]),
            dict(self.raw, password="inline"),
            dict(self.raw, vulti=dict(self.raw["vulti"], command="relative")),
        ]:
            with self.assertRaises(ValueError):
                e.alias_profile(cfg)
        self.assertNotEqual(
            e.binding(self.cfg),
            e.binding(e.alias_profile(dict(self.raw, simplelogin=[]))),
        )

    def test_arming_checks_worker_keeps_original_profile(self):
        e.PROFILE.write_text("unchanged")
        with (
            patch.object(e.owner, "delegated", return_value=True),
            patch.object(e.owner, "prepare_socket"),
            patch.object(e, "bot_uid", return_value=100),
            patch.object(e.sys, "stdin") as stdin,
            patch.object(e, "listen") as listen,
        ):
            stdin.buffer = io.BytesIO(json.dumps(self.raw).encode())
            e.arm(headless="--simplelogin")
            listen.assert_called_once_with(
                self.cfg, None, [], 100, None, approved=self.approved
            )
        self.assertEqual(e.PROFILE.read_text(), "unchanged")

    def test_only_alias_selector_and_preserve_policy(self):
        get = AsyncMock(return_value="synthetic-key")

        @asynccontextmanager
        async def opened(source):
            self.assertEqual(set(source), {"command", "simplelogin"})
            yield get

        def activate(adapter, *, attach):
            self.assertFalse(attach)
            self.assertEqual(adapter["key"], "synthetic-key")
            self.assertTrue(adapter["write"])
            self.assertFalse(adapter["forwarding"] or adapter["delete"])
            return {k: v for k, v in adapter.items() if k != "key"}

        with (
            patch.object(e.owner, "activate_aliases", side_effect=activate),
            patch.object(e.owner, "delegated", return_value=True),
            patch.object(e, "bot_uid", return_value=101),
            patch.object(e, "peer", return_value=101),
            patch.object(vulti_source, "open_source", opened),
            patch.object(e, "enrollment") as initial,
            socket.socket(socket.AF_UNIX) as listener,
            socket.socket(socket.AF_UNIX) as client,
        ):
            listener.bind(str(e.SOCKET))
            listener.listen(1)
            thread = threading.Thread(
                target=e.serve,
                args=(
                    listener,
                    self.cfg,
                    None,
                    [],
                    101,
                    time.monotonic() + 5,
                    None,
                    e.SOCKET.stat().st_ino,
                    self.approved,
                ),
            )
            thread.start()
            client.connect(str(e.SOCKET))
            asyncio.run(e.offer(client, self.cfg))
            thread.join(3)
            self.assertFalse(e.SOCKET.exists())
            initial.assert_not_called()
        get.assert_awaited_once_with("simplelogin-api-key")
        self.assertEqual(
            json.loads(self.path.read_text()), dict(self.policy, simplelogin=True)
        )
        root = json.loads(self.config.read_text())
        self.assertEqual(root["protonlite"], self.local)
        self.assertTrue(root["simplelogin"]["write"])

    def test_changed_or_ineligible_account_never_requests_key(self):
        with patch.object(e, "credential") as read:
            for change in (
                dict(grants=[]),
                dict(simplelogin=True),
                dict(user_id="changed"),
                dict(uid=0),
            ):
                self.path.write_text(json.dumps(dict(self.policy, **change)))
                with self.assertRaises((SystemExit, PermissionError)):
                    e.attach_simplelogin(self.cfg, self.approved, None)
            self.path.write_text(json.dumps(self.policy))
            self.alias.write_text("preserve")
            with self.assertRaises(SystemExit):
                e.attach_simplelogin(self.cfg, self.approved, None)
            self.assertEqual(self.alias.read_text(), "preserve")
            self.alias.unlink()
            for change in [
                dict(simplelogin={}),
                dict(protonlite=dict(self.local, token="x" * 64)),
            ]:
                self.config.write_text(
                    json.dumps(
                        dict(
                            {"backend": "protonlite", "protonlite": self.local},
                            **change,
                        )
                    )
                )
                with self.assertRaises(ValueError):
                    e.attach_simplelogin(self.cfg, self.approved, None)
            read.assert_not_called()

    def test_rollback_on_worker_rejection(self):
        def activate(adapter, *, attach):
            self.alias.write_text("synthetic")
            return {"bad": "payload"}

        with (
            patch.object(e, "credential", return_value="synthetic-key"),
            patch.object(e.owner, "activate_aliases", side_effect=activate),
            patch.object(e.owner, "stop_service") as stop,
        ):
            with self.assertRaises(ValueError):
                e.attach_simplelogin(self.cfg, self.approved, None)
            stop.assert_called_once_with("simplelogin")
        self.assertFalse(self.alias.exists())
        self.assertEqual(json.loads(self.path.read_text()), self.policy)
        self.assertNotIn("simplelogin", json.loads(self.config.read_text()))

    def test_alias_trigger_refuses_proton_requests(self):
        left, right = socket.socketpair()
        with left, right, patch.object(vulti_source, "open_source") as opened:
            left.sendall(b"proton-password\n")
            with self.assertRaises(PermissionError):
                asyncio.run(e.offer(right, self.cfg))
            opened.assert_not_called()
