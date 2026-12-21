import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PREFLIGHT = ROOT / "deploy" / "preflight.sh"


def run_preflight(script, env=None):
    merged = os.environ.copy()
    if env:
        merged.update(env)
    return subprocess.run(["bash", "-c", f"source '{PREFLIGHT}'; {script}"],
                          check=False, capture_output=True, text=True, env=merged)


class Preflight(unittest.TestCase):
    def os_release(self, content):
        handle = tempfile.NamedTemporaryFile("w", delete=False)
        self.addCleanup(lambda: os.unlink(handle.name))
        handle.write(content)
        handle.close()
        return handle.name

    def test_bot_users(self):
        user = os.environ.get("USER") or subprocess.check_output(["id", "-un"], text=True).strip()
        self.assertEqual(run_preflight(f"vultimail_bot_user_ok {user}").returncode, 0)
        box = run_preflight("vultimail_bot_user_ok box")
        if subprocess.run(["id", "-u", "box"], capture_output=True).returncode == 0:
            self.assertEqual(box.returncode, 0)
        else:
            self.assertNotEqual(box.returncode, 0)
        for bad in ("root", "grokbot", "Box", "bad user", ""):
            self.assertNotEqual(run_preflight(f"vultimail_bot_user_ok '{bad}'").returncode, 0)

    def test_supported_operating_systems(self):
        cases = {
            'ID=ubuntu\nVERSION_ID="22.04"\n': 0,
            'ID=ubuntu\nVERSION_ID="24.04"\n': 0,
            'ID=debian\nVERSION_ID="12"\n': 0,
            'ID=debian\nVERSION_ID="13"\n': 0,
            'ID=ubuntu\nVERSION_ID="20.04"\n': 1,
            'ID=debian\nVERSION_ID="11"\n': 1,
            'ID=fedora\nVERSION_ID="41"\n': 1,
        }
        for content, expected in cases.items():
            path = self.os_release(content)
            result = run_preflight("vultimail_supported_os", {"VULTIMAIL_OS_RELEASE": path})
            self.assertEqual(result.returncode, expected, content)

    def test_systemd_detection_requires_runtime_and_pid1(self):
        runtime = tempfile.TemporaryDirectory()
        self.addCleanup(runtime.cleanup)
        missing = str(Path(runtime.name) / "missing")
        present = str(Path(runtime.name) / "systemd")
        Path(present).mkdir()
        self.assertNotEqual(run_preflight("vultimail_systemd_running", {
            "VULTIMAIL_SYSTEMD_RUNTIME": missing,
            "VULTIMAIL_PID1_COMM": "systemd",
        }).returncode, 0)
        self.assertNotEqual(run_preflight("vultimail_systemd_running", {
            "VULTIMAIL_SYSTEMD_RUNTIME": present,
            "VULTIMAIL_PID1_COMM": "tini",
        }).returncode, 0)
        self.assertEqual(run_preflight("vultimail_systemd_running", {
            "VULTIMAIL_SYSTEMD_RUNTIME": present,
            "VULTIMAIL_PID1_COMM": "systemd",
        }).returncode, 0)
        standalone = run_preflight("vultimail_init_mode", {
            "VULTIMAIL_SYSTEMD_RUNTIME": missing,
            "VULTIMAIL_PID1_COMM": "tini",
        })
        self.assertEqual(standalone.stdout.strip(), "standalone")

    def test_install_help_and_non_root(self):
        help_text = subprocess.run([str(ROOT / "install.sh"), "--help"],
                                   check=True, capture_output=True, text=True)
        self.assertIn("BOT_LINUX_USER", help_text.stdout)
        wrapper = subprocess.run([str(ROOT / "install-ubuntu.sh"), "--help"],
                                 check=True, capture_output=True, text=True)
        self.assertIn("BOT_LINUX_USER", wrapper.stdout)
        if os.geteuid() != 0:
            denied = subprocess.run([str(ROOT / "install.sh"), "ubuntu"],
                                    capture_output=True, text=True)
            self.assertNotEqual(denied.returncode, 0)
            self.assertIn("sudo", denied.stderr)


class LiveHost(unittest.TestCase):
    def test_current_host_is_classified(self):
        os_result = run_preflight("vultimail_supported_os")
        mode = run_preflight("vultimail_init_mode")
        self.assertEqual(mode.returncode, 0)
        self.assertIn(mode.stdout.strip(), ("systemd", "standalone"))
        if Path("/etc/os-release").is_file():
            data = Path("/etc/os-release").read_text()
            if "ID=debian" in data or "ID=ubuntu" in data:
                self.assertIn(os_result.returncode, (0, 1))
