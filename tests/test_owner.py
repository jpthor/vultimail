from pathlib import Path
import unittest
from unittest.mock import patch
from deploy import owner


class OwnerServices(unittest.TestCase):
    @patch.object(owner, "run")
    @patch("subprocess.run")
    @patch.object(Path, "exists", return_value=True)
    def test_systemd_owner_units(self, exists, process, run):
        process.return_value.returncode = 0
        owner.start(names=("protonlite", "simplelogin"), restart=True)
        for name in ("protonlite", "simplelogin"):
            unit = f"vultimail-{name}.service"
            run.assert_any_call("systemctl", "--user", "enable", unit)
            run.assert_any_call("systemctl", "--user", "restart", unit)

    @patch.object(owner, "run")
    @patch("subprocess.run")
    @patch.object(Path, "exists", return_value=False)
    def test_standalone_start_is_idempotent(self, exists, process, run):
        process.return_value.returncode = 0
        owner.start(names=("protonlite", "simplelogin"))
        run.assert_not_called()
        process.return_value.returncode = 1
        owner.start(names=("protonlite", "simplelogin"))
        self.assertEqual(run.call_count, 2)
        for call in run.call_args_list:
            self.assertEqual(call.args[:4], ("tmux", "-L", "vultimail", "new-session"))
