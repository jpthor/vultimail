import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from deploy import owner

ROOT = Path(__file__).resolve().parents[1]


class Delegation(unittest.TestCase):
    def test_role_checks(self):
        # Exercise the host layout without using real host users or privileges.
        script = r"""
        source deploy/preflight.sh
        SUDO_USER=box
        id() {
          case "$*" in
            -u\ box|-u\ aliasbox) echo 101 ;;
            -u\ root) echo 0 ;;
            -u\ *) echo 102 ;;
            -Gn\ client) echo 'client vultimail-clients' ;;
            -Gn\ *) echo users ;;
            absent) return 1 ;;
          esac
        }
        vultimail_check_roles "$1" "$2"
        """
        for bot, login, ok in [
            ("box", "protonbridge", True), ("box", "", False),
            ("box", "box", False), ("box", "aliasbox", False),
            ("box", "client", False), ("box", "vultimail", False),
            ("box", "root", False), ("box", "absent", False),
            ("root", "protonbridge", False), ("vultimail", "", False),
            ("another", "", True),
        ]:
            with self.subTest(bot=bot, login=login):
                result = subprocess.run(["bash", "-c", script, "test", bot, login],
                                        cwd=ROOT, capture_output=True)
                self.assertEqual(result.returncode == 0, ok, result.stderr)

    def test_exact_rules(self):
        rules = subprocess.check_output(
            ["bash", "-c", "source deploy/preflight.sh; vultimail_owner_rules 101"],
            cwd=ROOT, text=True)
        expected = {"--policy", "--activate-lite",
                    "--reset-lite", "--save-simplelogin", "--save-senders", "--save-filters", "--save-schedule", "--save-calendar-admin"}
        self.assertEqual(set(rules.splitlines()), {
            "#101 ALL=(root) NOPASSWD: NOSETENV: /usr/local/bin/vultimail-setup " + action
            for action in expected})
        if shutil.which("visudo"):
            with tempfile.NamedTemporaryFile("w") as f:
                f.write(rules)
                f.flush()
                subprocess.run(["visudo", "-cf", f.name], check=True, capture_output=True)

    def test_owner_uses_prepared_directories_without_general_sudo(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(owner, "run") as run:
            root = Path(tmp)
            with patch.object(owner, "BASE", root):
                marker = root / "delegated-owner"
                marker.write_text(str(os.getuid()))
                owner.authorize_setup()
                owner.prepare_socket(root)
                with self.assertRaises(SystemExit):
                    owner.prepare_socket(root / "missing")
                link = root / "link"
                link.symlink_to(root)
                with self.assertRaises(SystemExit):
                    owner.prepare_socket(link)
                run.assert_not_called()
                marker.unlink()
                owner.authorize_setup()
                run.assert_called_once_with("sudo", "-v")
