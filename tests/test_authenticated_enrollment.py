"""Synthetic SRP peer, in-process OpenPGP keys and isolated mock storage only."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from auth_fixture import ADDRESS, SESSION, prepare

MOCK = os.environ.get("VULTIMAIL_AUTH_MOCK_BIN")


@unittest.skipUnless(MOCK, "set VULTIMAIL_AUTH_MOCK_BIN to a mock-linked owner")
class NativeEnrollment(unittest.TestCase):
    def setUp(self):
        self.binary = Path(MOCK).resolve(strict=True)
        self.assertEqual(self.binary.name, "vultimail-auth-mock")
        temp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        source = self.root / "public"
        source.mkdir()
        self.env = prepare(source)
        self.env.update(
            VULTIMAIL_AUTH_DIR=str(self.root),
            VULTIMAIL_AUTH_ENROLL="1",
            VM_ENROLL_FIXTURE="1",
            PATH="",
        )
        policy = self.root / "policy.json"
        policy.write_bytes((source / "policy.json").read_bytes())
        policy.chmod(0o600)
        self.target = self.root / SESSION

    def enroll(self, code="123456", expected=5):
        payload = {
            "username": ADDRESS,
            "password": "offline-enrollment-fixture",
            "totp": code,
        }
        reply = subprocess.run(
            [str(self.binary)],
            input=(json.dumps(payload) + "\n").encode(),
            capture_output=True,
            cwd=self.root,
            timeout=45,
            env=self.env,
            check=False,
        )
        self.assertEqual(reply.returncode, expected)
        self.assertEqual(len(reply.stdout) + len(reply.stderr), 0)

    def test_offline_enroll(self):
        self.enroll(expected=0)
        self.assertTrue(self.target.is_file())
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o600)

    def test_mismatched_server_proof(self):
        self.env["VM_ENROLL_WRONG_PROOF"] = "1"
        self.enroll()
        self.assertFalse(self.target.exists())

    def test_rejected_factor(self):
        self.enroll(code="654321")
        self.assertFalse(self.target.exists())
