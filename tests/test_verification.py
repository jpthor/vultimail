"""Exercise the enrollment subprocess with a synthetic SDK and no network."""

import asyncio
import io
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from deploy import enrollment as e, verification as v

SDK = """
import sys, time
from types import SimpleNamespace
__version__ = '0.4.0+jpthor.12.vulti2'
class ProtonMail:
    @staticmethod
    def login(user, password, **kwargs):
        assert kwargs["verification_rounds"] == 2
        assert kwargs["verification_method"] == "captcha"
        assert password == b"synthetic-password"
        print("synthetic-library-warning", file=sys.stderr)
        if user == "error":
            raise ValueError("synthetic-password 123456 session-token")
        challenge = SimpleNamespace(
            token="session-token", methods=["captcha"],
            web_url="https://verify.proton.me/?methods=captcha&token=private-fixture",
            expires_at=time.time() + (-1 if user == "expired" else 60))
        assert kwargs["verification_prompt"](challenge) == "session-token"
        if user != "double":
            assert kwargs["totp_prompt"]() == "123456"
        if user in ("double", "after"):
            challenge.token = "fresh-token"
            challenge.web_url += "-second"
            assert kwargs["verification_prompt"](challenge) == "fresh-token"
        if user == "salts":
            class APIError(Exception):
                status = 400
                code = 2001
            raise APIError("session-token")
"""


class Verification(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.stage = self.root / "stage"
        self.stage.mkdir(mode=0o700)
        (self.stage / "protonlite-recipient").write_text("A" * 40)
        py = self.root / "lite-venv/bin/python"
        py.parent.mkdir(parents=True)
        py.symlink_to(sys.executable)
        for name in ("protonlite_service.py", "verification.py"):
            shutil.copy(Path(e.__file__).with_name(name), self.root)
        (self.root / "lite.py").write_text("def session_name(fp): return 'session'")
        provider = self.root / "protonlite_provider"
        provider.mkdir()
        (provider / "__init__.py").touch()
        (provider / "provider.py").write_text(
            "ProtonProvider = None\ndef identity(*a, **kw): return {'ok':True}"
        )
        (self.root / "protonlite.py").write_text(SDK)

    def attempt(self, user, answer="y"):
        calls = []
        notices = []

        async def credential(kind, helper):
            calls.append(kind)
            return {"proton-password": "synthetic-password", "proton-totp": "123456"}[
                kind
            ]

        def notify(line):
            self.assertEqual(line, b"captcha\n")
            notices.append(line)
            expected = ["proton-password"]
            if user == "after" and len(notices) == 2:
                expected.append("proton-totp")
            self.assertEqual(calls, expected)
            self.assertEqual(
                (self.root / "verification.sock").stat().st_mode & 0o777, 0o600
            )
            with (
                patch.object(os, "isatty", return_value=True),
                patch("builtins.input", return_value=answer),
                patch("sys.stderr", new_callable=io.StringIO) as terminal,
                patch("sys.stdout", new_callable=io.StringIO),
            ):
                if answer == "y":
                    v.confirm(self.root)
                else:
                    with self.assertRaises(SystemExit):
                        v.confirm(self.root)
                self.assertIn("token=private-fixture", terminal.getvalue())
                self.assertEqual("-second" in terminal.getvalue(), len(notices) == 2)

        cfg = dict(username=user, calendars=[], totp=True)
        with (
            patch.object(e.owner, "BASE", self.root),
            patch.object(e, "credential", credential),
        ):
            try:
                return asyncio.run(
                    asyncio.wait_for(e.authenticate(cfg, self.stage, (), notify), 8)
                )
            finally:
                self.assertFalse((self.root / "verification.sock").exists())
                if user in ("double", "after"):
                    self.assertEqual(len(notices), 2)
                if user not in ("ok", "salts", "after") or answer != "y":
                    self.assertNotIn("proton-totp", calls)

    def test_second_captcha_with_and_without_totp(self):
        for user in ("double", "after"):
            self.assertEqual(self.attempt(user), {"ok": True})

    def test_owner_completion_then_totp(self):
        self.assertEqual(self.attempt("ok"), {"ok": True})

    def test_api_failure_after_totp(self):
        with self.assertRaises(e.EnrollmentDiagnostic) as error:
            self.attempt("salts")
        self.assertIn("SDK requested TOTP.", str(error.exception))
        self.assertIn("HTTP 400, Proton code 2001", str(error.exception))
        self.assertNotIn("session-token", str(error.exception))

    def test_failure_diagnostics(self):
        for user, answer, expected in [
            ("error", "y", "ValueError"),
            ("expired", "y", "TimeoutError"),
            ("ok", "n", "PermissionError"),
        ]:
            with self.assertRaises(e.EnrollmentDiagnostic) as error:
                self.attempt(user, answer)
            report = str(error.exception)
            self.assertIn(expected, report)
            self.assertIn("SDK did not request TOTP.", report)
            self.assertIn("protonlite_service.py:", report)
            for secret in (
                "synthetic-",
                "123456",
                "session-token",
                "private-fixture",
                "https://",
            ):
                self.assertNotIn(secret, report)

    def test_import_failure(self):
        (self.root / "protonlite.py").write_text("import missing_fixture_dependency")
        with self.assertRaisesRegex(
            e.EnrollmentDiagnostic, "Cannot import missing_fixture_dependency"
        ):
            self.attempt("error")

    def test_only_proton_and_private_terminal(self):
        for url in (
            "https://verify.proton.me.invalid/",
            "https://verify.proton.me@evil.invalid/",
            "http://verify.proton.me/",
            "https://verify.proton.me/?x=\x1b",
        ):
            with self.assertRaises(ValueError):
                v.check_url(url)
        with (
            patch.object(os, "isatty", return_value=False),
            self.assertRaises(SystemExit),
        ):
            v.confirm(self.root)

    def test_bot_notice_and_resume(self):
        with patch("sys.stderr", new_callable=io.StringIO) as output:
            self.assertEqual(
                e.read_status(io.BytesIO(b"captcha\ncaptcha\nproton-totp\n")),
                b"proton-totp\n",
            )
            self.assertEqual(output.getvalue().count("--verify"), 2)
            self.assertNotIn("https://", output.getvalue())
