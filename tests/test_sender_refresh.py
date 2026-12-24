"""Exercise sender changes without a live connector or Proton credentials."""

import builtins
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deploy import owner


class SenderRefresh(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.path = root / "protonlite.json"
        self.config = root / "config.json"
        self.addresses = ["one@example.org", "two@example.org"]
        self.local = dict(
            uid=101,
            token="a" * 64,
            services=["calendar", "contacts", "drive"],
            grants=["send", "draft", "contact_details", "event_edit"],
            folders=["INBOX"],
            senders=self.addresses[:1],
        )
        self.policy = dict(
            self.local,
            user_id="owner",
            calendar_id="default-id",
            calendars={"calendar-4": "other"},
            drive_root="/",
            simplelogin=True,
            blocked_senders=["blocked@example.org"],
        )
        self.cfg = dict(
            backend="protonlite", protonlite=self.local, simplelogin={"token": "b" * 64}
        )
        self.original = json.dumps(self.policy, indent=2)
        self.path.write_text(self.original)
        self.config.write_text(json.dumps(self.cfg))
        self.mock(owner, "STATE", root)
        self.mock(owner.os, "getuid").return_value = 101
        self.mock(owner, "authorize_setup")
        self.mock(owner, "stop_lite")
        self.start = self.mock(owner, "start")
        self.inventory = self.mock(owner.subprocess, "check_output")
        self.inventory.return_value = json.dumps(
            dict(user_id="owner", senders=self.addresses)
        )
        self.probe = self.mock(owner, "probe_lite")
        self.run = self.mock(owner, "run")
        self.run.side_effect = self.commit
        self.output = self.mock(builtins, "print")

    def mock(self, *args):
        p = patch.object(*args)
        self.addCleanup(p.stop)
        return p.start()

    def commit(self, *args, **kwargs):
        self.assertEqual(
            args, ("sudo", "-n", "/usr/local/bin/vultimail-setup", "--save-senders")
        )
        owner.save_senders(self.config, 101, **json.loads(kwargs["input"]))

    def refresh(self, *answers):
        with patch("builtins.input", side_effect=answers):
            owner.refresh_senders()

    def test_private_workflow_grants_are_independent(self):
        for flag, name in (
            ("--calendar-admin", "calendar_admin"),
            ("--schedule", "schedule"),
        ):

            def commit(*args, **kwargs):
                self.assertEqual(owner.SAVE_OPTIONS[args[-1]], name)
                owner.save_option(
                    self.config, 101, **json.loads(kwargs["input"]), option=name
                )

            self.run.side_effect = commit
            with (
                patch.object(owner.os, "isatty", return_value=True),
                patch.object(owner.sys, "argv", ["setup", flag]),
                patch("builtins.input", side_effect=["ENABLE", "DISABLE"]),
                patch.object(owner.lite, "call", return_value={}) as probe,
            ):
                owner.owner_action()
                active = json.loads(self.config.read_text())["protonlite"]
                self.assertEqual(active["grants"], [*self.local["grants"], name])
                if name == "calendar_admin":
                    probe.assert_called_once_with(
                        active, "calendar_access", calendar="default"
                    )
                else:
                    probe.assert_not_called()
                owner.owner_action()
                self.assertEqual(json.loads(self.config.read_text()), self.cfg)
            with self.assertRaises(ValueError):
                owner.option_grants(dict(self.local, grants=["draft"]), 101, True, name)

    def test_filter_toggle_is_explicit_and_preserves_all_other_permissions(self):
        def commit(*args, **kwargs):
            self.assertEqual(args[-1], "--save-filters")
            owner.save_option(self.config, 101, **json.loads(kwargs["input"]))

        self.run.side_effect = commit
        with (
            patch("builtins.input", side_effect=["", "ENABLE", "DISABLE"]),
            patch.object(owner.lite, "call", return_value={"filters": []}) as call,
        ):
            owner.configure_option()
            self.assertEqual(self.path.read_text(), self.original)
            self.run.assert_not_called()
            owner.configure_option()
            active = dict(self.local, grants=self.local["grants"] + ["filters"])
            self.assertEqual(
                json.loads(self.config.read_text()), dict(self.cfg, protonlite=active)
            )
            self.assertEqual(
                json.loads(self.path.read_text()), dict(self.policy, **active)
            )
            call.assert_called_once_with(active, "list_filters", offset=0, limit=1)
            owner.configure_option()
            self.assertEqual(json.loads(self.config.read_text()), self.cfg)
            self.assertEqual(json.loads(self.path.read_text()), self.policy)
            call.assert_called_once()

    def test_filter_setup_refuses_background_and_stale_or_readonly_scopes(self):
        with (
            patch.object(owner.sys, "argv", ["setup", "--filters"]),
            patch.object(owner.os, "isatty", return_value=False),
            self.assertRaises(SystemExit),
        ):
            owner.owner_action()
        for uid, local, enabled in (
            (102, self.local, True),
            (101, self.local, "yes"),
            (101, dict(self.local, services=[]), True),
            (101, self.local, False),
        ):
            with self.assertRaises(ValueError):
                owner.save_option(self.config, uid, local, enabled)
        self.assertEqual(json.loads(self.config.read_text()), self.cfg)
        with self.assertRaises(ValueError):
            owner.option_grants(dict(self.local, grants=["content"]), 101, True)
        self.run.assert_not_called()

    def test_filter_probe_failure_rolls_back(self):
        with (
            patch("builtins.input", return_value="ENABLE"),
            patch.object(owner.lite, "call", side_effect=ValueError()),
            self.assertRaisesRegex(SystemExit, "restored"),
        ):
            owner.configure_option()
        self.assertEqual(self.path.read_text(), self.original)
        self.assertEqual(json.loads(self.config.read_text()), self.cfg)
        self.run.assert_not_called()

    def test_add_then_remove_preserves_other_scopes(self):
        for raw, selected in [("1 2", self.addresses), ("2", self.addresses[1:])]:
            self.refresh("y", raw, "APPLY")
            updated = dict(self.local, senders=selected)
            self.assertEqual(
                json.loads(self.path.read_text()), dict(self.policy, senders=selected)
            )
            self.assertEqual(
                json.loads(self.config.read_text()), dict(self.cfg, protonlite=updated)
            )
            self.probe.assert_called_with(updated)
            self.output.assert_any_call("Proposed", ascii(selected))
            self.assertEqual(self.inventory.call_args.args[0][-1], "--identity")
        for path in (self.path, self.config):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertTrue(
            all(
                c.kwargs == {"names": ("protonlite",)}
                for c in self.start.call_args_list
            )
        )

    def test_cancel_noop_invalid(self):
        for raw in ("*", "0", "2 2", "3", "other@example.org"):
            with self.assertRaises(SystemExit):
                self.refresh("y", raw)
        self.refresh("n")
        self.refresh("y", "")
        self.refresh("y", "1")
        self.refresh("y", "2", "apply")
        self.run.assert_not_called()
        self.probe.assert_not_called()
        self.assertEqual(self.path.read_text(), self.original)

    def test_requires_private_owner_and_sending_grant(self):
        with (
            patch.object(owner.sys, "argv", ["setup", "--refresh-senders"]),
            patch.object(owner.os, "isatty", return_value=False),
            self.assertRaises(SystemExit),
        ):
            owner.owner_action()
        for change in (dict(uid=102), dict(grants=["draft"])):
            self.path.write_text(json.dumps(dict(self.policy, **change)))
            with self.assertRaises(SystemExit):
                self.refresh()
        self.inventory.assert_not_called()

    def test_wrong_account_or_invalid_inventory(self):
        for user, addresses in (
            ("wrong", self.addresses),
            ("owner", []),
            ("owner", self.addresses * 2),
            ("owner", ["bad"]),
        ):
            self.inventory.return_value = json.dumps(
                dict(user_id=user, senders=addresses)
            )
            with self.assertRaises((SystemExit, ValueError)):
                self.refresh("y")
        self.assertEqual(self.start.call_count, 4)
        self.run.assert_not_called()

    def test_rollback_before_commit_and_on_stale_connector(self):
        self.probe.side_effect = ValueError()
        with self.assertRaisesRegex(SystemExit, "restored"):
            self.refresh("y", "2", "APPLY")
        self.run.assert_not_called()
        self.assertEqual(self.path.read_text(), self.original)
        self.probe.side_effect = None
        changed = dict(self.cfg, protonlite=dict(self.local, token="c" * 64))
        self.config.write_text(json.dumps(changed))
        with self.assertRaisesRegex(SystemExit, "restored"):
            self.refresh("y", "2", "APPLY")
        self.assertEqual(self.path.read_text(), self.original)
        self.assertEqual(json.loads(self.config.read_text()), changed)

    def test_delegated_helper_rejects_invalid_changes(self):
        for uid, senders in [
            (102, self.addresses),
            (101, []),
            (101, ["*"]),
            (101, self.addresses * 2),
        ]:
            with self.assertRaises(ValueError):
                owner.save_senders(self.config, uid, self.local, senders)
        self.assertEqual(json.loads(self.config.read_text()), self.cfg)
