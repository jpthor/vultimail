import os
from pathlib import Path
import pty
import subprocess
import tempfile
import unittest


class LoginTest(unittest.TestCase):
    def test_bridge_cli(self):
        launcher = Path(__file__).resolve().parents[1] / "deploy/vultimail-login"
        with tempfile.TemporaryDirectory() as tmp:
            def stub(name, body):
                path = Path(tmp) / name
                path.write_text("#!/bin/sh\n" + body + "\n")
                path.chmod(0o755)

            stub("protonmail-bridge", 'echo "$# $*" > "$RESULT"')
            stub("id", 'echo owner')
            stub("vultimail-setup", 'echo "$# $*" > "$RESULT"')
            local = Path(tmp) / "login"
            local.write_text(launcher.read_text().replace("/usr/local/bin/vultimail-setup",str(Path(tmp)/"vultimail-setup")))
            local.chmod(0o755)
            launcher = local
            result = Path(tmp) / "args"
            env = dict(os.environ, PATH=tmp + ":/usr/bin:/bin", RESULT=str(result))
            master, terminal = pty.openpty()
            self.addCleanup(os.close, master)
            self.addCleanup(os.close, terminal)

            def launch(*args, fd=terminal):
                return subprocess.run([launcher, *args], env=env, stdin=fd,
                                      stdout=fd, stderr=fd, timeout=5).returncode

            self.assertNotEqual(launch("unexpected"), 0)
            self.assertNotEqual(launch(fd=subprocess.DEVNULL), 0)
            self.assertFalse(result.exists())
            self.assertEqual(launch(), 0)
            self.assertEqual(result.read_text(), "1 --login\n")
            result.unlink()
            self.assertEqual(launch("--bridge"), 0)
            self.assertEqual(result.read_text(), "1 -c\n")
            result.unlink()
            stub("id", 'echo "box vultimail-clients"')
            self.assertNotEqual(launch(), 0)
            self.assertFalse(result.exists())
