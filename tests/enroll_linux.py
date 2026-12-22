"""Disposable Linux CI only. Arm a synthetic helper that always refuses before login."""

import json
import os
import sys
from unittest.mock import patch

sys.path.insert(0, "/opt/vultimail")
import enrollment as e

os.umask(0o077)
with e.owner.setup_lock():
    e.PROFILE.write_text(
        json.dumps(
            dict(
                bot="box",
                username="fixture@example.invalid",
                access="metadata",
                senders=[],
                calendars=[],
                contacts=False,
                drive="",
                totp=False,
            )
        )
    )
    e.HELPER.write_text("""#!/bin/sh
set -eu
[ "$1" = proton-password ]
echo invoked >> calls
echo synthetic-private-output
echo synthetic-private-error >&2
exit 1
""")
    e.HELPER.chmod(0o700)
    # Exercise the installed listener and policy command, with no real GPG prompt.
    original = e.subprocess.check_output

    def fixture(args, **opts):
        if args[0] == "gpg":
            return opts["input"]
        return original(args, **opts)

    with (
        patch.object(e.owner, "recipient", return_value="A" * 40),
        patch("builtins.input", return_value="y"),
        patch.object(e.subprocess, "check_output", side_effect=fixture),
    ):
        e.arm()
