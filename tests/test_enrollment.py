"""Offline agent bootstrap tests. Synthetic profile, helper, SDK and socket only."""

import asyncio
import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from deploy import enrollment as e
from suite import Denied


class Enrollment(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for obj, key, value in [
            (e.owner, "BASE", self.root),
            (e.owner, "STATE", self.root),
            (e, "SOCKET", self.root / "socket"),
            (e, "PROFILE", self.root / "agent.json"),
            (e, "HELPER", self.root / "helper"),
        ]:
            p = patch.object(obj, key, value)
            p.start()
            self.addCleanup(p.stop)
        self.cfg = dict(
            bot="box",
            username="owner@example.invalid",
            access="read-write",
            calendars=["Work"],
            contacts=False,
            drive="Team",
            senders=["a@example.invalid"],
            totp=True,
        )
        e.PROFILE.write_text(json.dumps(self.cfg))
        e.PROFILE.chmod(0o600)
        e.HELPER.write_text("""#!/bin/sh
[ "$#" = 1 ] || exit 3
echo "$1" >> selectors
case "$1" in
  proton-password) echo dummy ;;
  proton-totp) echo 123456 ;;
  simplelogin-api-key) echo synthetic-key ;;
  *) exit 2 ;;
esac
""")
        e.HELPER.chmod(0o700)
        self.details = dict(
            user_id="fixture",
            senders=self.cfg["senders"],
            calendars=[dict(name="Work", id="cal")],
        )

    def test_scope_is_exact(self):
        cfg = e.profile(e.PROFILE)
        local, policy = e.scope(cfg, self.details, ["@blocked.invalid"])
        self.assertEqual(local["services"], ["calendar", "drive"])
        self.assertEqual(policy["calendar_id"], "cal")
        self.assertEqual(policy["drive_root"], "Team")
        self.assertNotIn("shares", local["grants"])
        self.assertFalse({"filters", "schedule", "calendar_admin"}.intersection(local["grants"]))
        self.assertNotIn("username", local)
        with self.assertRaises(ValueError):
            e.scope(
                cfg, dict(self.details, calendars=self.details["calendars"] * 2), []
            )
        with self.assertRaises(PermissionError):
            e.scope(cfg, dict(self.details, senders=[]), [])

    def test_all_calendars_and_drive_root(self):
        cfg = e.validate_profile(dict(self.cfg, calendars=["*"], drive="/"))
        rows = [dict(name="Work", id="a"), dict(name="Work", id="b")]
        local, policy = e.scope(cfg, dict(self.details, calendars=rows), [])
        self.assertEqual(policy["calendar_id"], "a")
        self.assertEqual(policy["calendars"], {"calendar-2": "b"})
        self.assertEqual(policy["drive_root"], "/")
        self.assertIn("tree", local["grants"])
        self.assertNotIn("shares", local["grants"])
        self.assertFalse({"filters", "schedule", "calendar_admin"}.intersection(local["grants"]))
        for invalid in ([], rows[:1] * 2):
            with self.assertRaises(ValueError):
                e.scope(cfg, dict(self.details, calendars=invalid), [])
        for update in (dict(calendars=["*", "Work"]), dict(access="metadata", senders=[])):
            with self.assertRaises(ValueError):
                e.validate_profile(dict(cfg, **update))
        for path in ("//", "/Team", "Team/../Other"):
            with self.assertRaises(Denied):
                e.validate_profile(dict(cfg, drive=path))

    def test_profile_permissions_and_no_inline_secrets(self):
        e.PROFILE.chmod(0o644)
        with self.assertRaises(PermissionError):
            e.profile(e.PROFILE)
        e.PROFILE.chmod(0o600)
        for bad in (
            {"password": "dummy"},
            {"access": "all"},
            {"totp": "yes"},
            {"access": "metadata"},
            {"contacts": 1},
            {"simplelogin": ["arbitrary"]},
        ):
            e.PROFILE.write_text(json.dumps(dict(self.cfg, **bad)))
            with self.assertRaises(ValueError):
                e.profile(e.PROFILE)

    def test_generic_helper_and_sdk_pipes(self):
        py = self.root / "lite-venv/bin/python"
        py.parent.mkdir(parents=True)
        py.symlink_to(sys.executable)
        (self.root / "protonlite_service.py").write_text("""
import json,sys
assert sys.argv[1:] == ["--enroll"]
assert json.loads(input()) == ["owner@example.invalid","dummy",True,True]
print("TOTP",flush=True)
assert json.loads(input()) == "123456"
print('{"user_id":"fixture"}')
""")
        cfg = dict(self.cfg, simplelogin=[])
        result = asyncio.run(e.login(cfg, self.root, e.helper_identity()))
        self.assertEqual(result, ({"user_id": "fixture"}, "synthetic-key"))
        self.assertEqual(
            (self.root / "selectors").read_text().splitlines(),
            ["proton-password", "proton-totp", "simplelogin-api-key"],
        )

    def test_denied_changed_or_multiline_helper(self):
        original = e.helper_identity()
        for body in ("exit 1", "echo one; echo two", "echo"):
            e.HELPER.write_text("#!/bin/sh\n" + body + "\n")
            with self.assertRaises(ValueError):
                asyncio.run(e.credential("proton-password", e.helper_identity()))
        with self.assertRaises(PermissionError):
            asyncio.run(e.credential("proton-password", original))
        e.HELPER.chmod(0o755)
        with self.assertRaises(PermissionError):
            e.helper_identity()

    def test_one_shot_and_redaction(self):
        for error, expected in [
            (None, b"connected\n"),
            (RuntimeError("private"), b"failed\n"),
        ]:
            with (
                socket.socket(socket.AF_UNIX) as listener,
                patch.object(e, "peer", return_value=123),
                patch.object(e, "bot_uid", return_value=123),
                patch.object(e.owner, "delegated", return_value=True),
                patch.object(e, "enrollment", side_effect=error) as action,
            ):
                listener.bind(str(e.SOCKET))
                listener.listen(1)
                thread = threading.Thread(
                    target=e.serve,
                    args=(
                        listener,
                        self.cfg,
                        "f",
                        [],
                        123,
                        time.monotonic() + 5,
                        e.helper_identity(),
                        e.SOCKET.stat().st_ino,
                    ),
                )
                thread.start()
                with socket.socket(socket.AF_UNIX) as client:
                    client.settimeout(3)
                    client.connect(str(e.SOCKET))
                    client.sendall(e.REQUEST)
                    client.shutdown(socket.SHUT_WR)
                    self.assertEqual(client.recv(100), expected)
                thread.join(3)
                self.assertFalse(e.SOCKET.exists())
                action.assert_called_once()

    def test_expired_or_wrong_peer(self):
        with patch.object(e, "enrollment") as action:
            e.serve(None, self.cfg, "f", [], 123, time.monotonic() - 1, [], 0)
            with (
                socket.socket(socket.AF_UNIX) as listener,
                patch.object(e, "peer", return_value=321),
            ):
                listener.bind(str(e.SOCKET))
                listener.listen(1)
                with socket.socket(socket.AF_UNIX) as client:
                    client.connect(str(e.SOCKET))
                    with self.assertRaises(socket.timeout):
                        e.serve(
                            listener,
                            self.cfg,
                            "f",
                            [],
                            123,
                            time.monotonic() + 0.1,
                            [],
                            0,
                        )
            action.assert_not_called()

    def test_failed_activation_removes_staged_session(self):
        fp = "B" * 40
        name = e.lite.session_name(fp)
        (self.root / "protonlite-recipient").write_text(fp)

        async def fake_login(cfg, stage, helper, notify):
            (stage / name).write_text("synthetic")
            return self.details, None

        with (
            patch.object(e, "login", fake_login),
            patch.object(e.owner, "run"),
            patch.object(e.owner, "activate_account", side_effect=ValueError),
        ):
            with self.assertRaises(ValueError):
                e.enrollment(self.cfg, fp, [], ())
            self.assertFalse((self.root / name).exists())
            (self.root / name).write_text("existing")
            with self.assertRaises(PermissionError):
                e.enrollment(self.cfg, fp, [], ())
            self.assertEqual((self.root / name).read_text(), "existing")
