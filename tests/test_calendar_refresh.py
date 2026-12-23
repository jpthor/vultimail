"""Exercise the private owner flow with synthetic data and no running adapter."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deploy import owner


class CalendarRefresh(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "protonlite.json"
        self.policy = {
            "uid": os.getuid() or 1,
            "user_id": "account",
            "token": "f" * 64,
            "calendar_id": "archive",
            "calendars": {},
            "services": ["calendar", "drive", "contacts"],
            "grants": ["event_create", "event_edit", "contact_details"],
            "simplelogin": True,
            "senders": ["approved@example.org"],
            "drive_root": "Work",
            "blocked_senders": ["blocked@example.org"],
        }
        self.original = json.dumps(self.policy, indent=2)
        self.path.write_text(self.original)
        self.rows = [
            {"id": key, "name": name}
            for key, name in (
                ("archive", "Old"),
                ("shared", "Team"),
                ("new", "Personal"),
            )
        ]
        self.mock(owner, "STATE", self.root)
        self.mock(owner.os, "getuid").return_value = self.policy["uid"]
        self.stop = self.mock(owner, "stop_lite")
        self.start = self.mock(owner, "start")
        self.inventory = self.mock(owner.subprocess, "check_output")
        self.inventory.return_value = json.dumps(
            {"user_id": "account", "calendars": self.rows}
        )
        self.call = self.mock(owner.lite, "call")
        self.call.side_effect = [
            {"connected": True, "calendars": ["default", "calendar-2"]},
            {"ok": True},
        ]
        self.mock("builtins", "print")

    def mock(self, obj, name, *args):
        mocker = (
            patch("builtins." + name)
            if obj == "builtins"
            else patch.object(obj, name, *args)
        )
        self.addCleanup(mocker.stop)
        return mocker.start()

    def refresh(self, *answers):
        with patch("builtins.input", side_effect=answers):
            owner.refresh_calendars()

    def test_replace_archive_preserve_all_other_scopes(self):
        self.refresh("y", "3 2", "APPLY")
        updated = json.loads(self.path.read_text())
        self.assertEqual(
            updated,
            dict(
                self.policy,
                calendar_id="new",
                calendars={"calendar-2": "shared"},
                calendar_high_water=2,
            ),
        )
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.stop.call_count, 2)
        self.assertEqual(self.start.call_count, 2)
        self.assertTrue(
            all(
                c.kwargs == {"names": ("protonlite",)}
                for c in self.start.call_args_list
            )
        )
        self.assertEqual(
            [c.args[1] for c in self.call.call_args_list], ["list_calendars", "probe"]
        )
        self.assertEqual(self.call.call_args.args[0]["token"], self.policy["token"])

    def test_stable_aliases_and_no_reuse(self):
        previous = dict(
            self.policy, calendars={"calendar-5": "shared", "calendar-7": "gone"}
        )
        result = owner.calendar_selection(previous, self.rows, [3, 2])
        self.assertEqual(result["calendars"], {"calendar-5": "shared"})
        result = owner.calendar_selection(result, self.rows, [3, 2, 1])
        self.assertEqual(
            result["calendars"], {"calendar-5": "shared", "calendar-8": "archive"}
        )

    def test_bad_selection_and_cancellation(self):
        for raw in ("1 1", "0", "-1", "4", "*"):
            with self.assertRaises(SystemExit):
                self.refresh("y", raw)
        self.refresh("y", "3 2", "no")
        self.refresh("n")
        self.assertEqual(self.path.read_text(), self.original)
        self.call.assert_not_called()

    def test_wrong_account_and_failed_discovery_restart_unchanged(self):
        self.inventory.return_value = json.dumps(
            {"user_id": "other", "calendars": self.rows}
        )
        with self.assertRaises(SystemExit):
            self.refresh("y")
        self.inventory.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.refresh("y")
        self.assertEqual(self.start.call_count, 2)
        self.assertEqual(self.path.read_text(), self.original)

    def test_reject_noninteractive_or_missing_grants(self):
        with (
            patch.object(owner.sys, "argv", ["vultimail-setup", "--refresh-calendars"]),
            patch.object(owner.os, "isatty", return_value=False),
            self.assertRaises(SystemExit),
        ):
            owner.owner_action()
        self.path.write_text(json.dumps(dict(self.policy, grants=[])))
        with self.assertRaises(SystemExit):
            self.refresh()
        self.stop.assert_not_called()

    def test_probe_failure_restores_exact_previous_policy(self):
        self.call.side_effect = [
            {"connected": True, "calendars": ["default", "calendar-2"]},
            ValueError(),
        ]
        with self.assertRaisesRegex(SystemExit, "restored"):
            self.refresh("y", "3 2", "APPLY")
        self.assertEqual(self.path.read_text(), self.original)
        self.assertEqual(self.start.call_count, 3)
