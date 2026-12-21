import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deploy import owner
from suite import Denied


class OwnerTests(unittest.TestCase):
    @patch("builtins.input", return_value="2")
    @patch.object(owner.DAV, "probe")
    @patch.object(owner.DAV, "listing")
    def test_discovery_and_merge(self, listing, probe, choice):
        listing.return_value = {"more": False, "items": [
            {"collection": True, "name": "one", "path": "one"},
            {"collection": True, "name": "two", "path": "two words"},
        ]}
        services = owner.discover("user", "local", "other")
        self.assertEqual(services["calendar"]["url"], owner.CAL + "two%20words/")
        self.assertEqual(probe.call_count, 3)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            mail = {"folders": ["INBOX"], "mail_actions": ["organize"]}
            path.write_text(json.dumps(mail))
            owner.merge(path, services)
            self.assertEqual(json.loads(path.read_text()), {**mail, "dav": services})
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            saved = path.read_bytes()
            services["drive"]["write"] = True
            with self.assertRaises(ValueError):
                owner.merge(path, services)
            self.assertEqual(path.read_bytes(), saved)

    def test_wrong_or_failed_collection_is_not_healthy(self):
        api = owner.DAV("drive", dict(url=owner.DRIVE, password="local"))
        for href, code in [("/other/", 200), ("/", 403), ("http://example.org/", 200)]:
            raw = f"""<multistatus xmlns="DAV:"><response><href>{href}</href>
            <propstat><prop><resourcetype><collection/></resourcetype></prop>
            <status>HTTP/1.1 {code} result</status></propstat></response></multistatus>"""
            with patch.object(api, "request", return_value=(raw.encode(), "")):
                with self.assertRaises(Denied):
                    api.probe()

    @patch("os.getuid", return_value=123)
    @patch.object(Path, "read_text")
    def test_check_owner_before_sending_secret(self, read, uid):
        read.return_value = "header\n0: 0100007F:1F90 peer 0A tx tr retr 123"
        self.assertTrue(owner.owner_listener(8080))
        uid.return_value = 456
        self.assertFalse(owner.owner_listener(8080))

    @patch.object(owner, "run")
    @patch("subprocess.run")
    @patch.object(Path, "exists", return_value=True)
    def test_systemd_owner_units(self, exists, process, run):
        process.return_value.returncode = 0
        owner.start(restart=True)
        for name in ("carbonate", "drive"):
            unit = f"vultimail-{name}.service"
            run.assert_any_call("systemctl", "--user", "enable", unit)
            run.assert_any_call("systemctl", "--user", "restart", unit)

    @patch.object(owner, "run")
    @patch("subprocess.run")
    @patch.object(Path, "exists", return_value=False)
    def test_standalone_start_is_idempotent(self, exists, process, run):
        process.return_value.returncode = 0
        owner.start()
        run.assert_not_called()
        process.return_value.returncode = 1
        owner.start()
        self.assertEqual(run.call_count, 2)
        for call in run.call_args_list:
            self.assertEqual(call.args[:4], ("tmux", "-L", "vultimail", "new-session"))
