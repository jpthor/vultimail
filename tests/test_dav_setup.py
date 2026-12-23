"""No live services, network changes, or credentials."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import call, patch

from deploy import dav_setup as setup


class Managed(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = self.root / "dav.json"
        self.source = self.root / "config.json"
        self.source.write_text(
            json.dumps(
                {
                    "backend": "protonlite",
                    "protonlite": {
                        "services": ["contacts"],
                        "token": "test",
                        "grants": ["contact_details", "contact_create", "contact_edit"],
                    },
                    "simplelogin": {"token": "synthetic"},
                }
            )
        )
        self.url = "https://box.test.ts.net"
        self.args = SimpleNamespace(
            username="test@example.org", funnel=True, private=False, url=None
        )
        self.mock("CONFIG", self.config)
        self.mock("bot").return_value = SimpleNamespace(
            pw_uid=123, pw_gid=456, pw_name="box", pw_dir="/home/box"
        )
        self.mock("dependencies")
        self.command = self.mock("command")
        self.start = self.mock("start")
        self.ready = self.mock("ready")
        self.ts = self.mock("tailscale")
        self.ts.return_value = self.url

    def mock(self, name, *args):
        p = patch.object(setup, name, *args)
        self.addCleanup(p.stop)
        return p.start()

    def test_attach_then_rerun_preserves_existing_services(self):
        before = self.source.read_bytes()
        route = self.mock("has_route")
        route.side_effect = [False, False, True, True, True]
        cfg = setup.setup(self.args, None)
        self.assertEqual(
            self.ready.call_args_list, [call(cfg, False, 30), call(cfg, True, 45)]
        )
        self.assertEqual(json.loads(self.config.read_text()), cfg)
        self.assertNotIn("synthetic", self.config.read_text())
        self.assertEqual(setup.setup(self.args, cfg), cfg)
        self.command.assert_called_once_with(
            setup.TS, "funnel", "--bg", "--https=443", setup.TARGET
        )
        self.assertEqual(before, self.source.read_bytes())

    def calendar_config(self):
        data = json.loads(self.source.read_text())
        data["protonlite"]["services"].append("calendar")
        data["protonlite"]["grants"].extend(["event_create", "event_edit"])
        self.source.write_text(json.dumps(data))

    def test_missing_calendar_grants_leave_gateway_untouched(self):
        stop = self.mock("stop")
        self.args.with_calendar = True
        with self.assertRaises(SystemExit):
            setup.setup(self.args, None)
        with self.assertRaises(SystemExit):
            setup.switch_calendar({}, True)
        self.assertFalse(self.config.exists())
        self.start.assert_not_called()
        stop.assert_not_called()

    def test_manage_multiple_calendars(self):
        self.calendar_config()
        self.mock("has_route").return_value = True
        self.mock("running").return_value = True
        stop = self.mock("stop")
        cfg = setup.setup(self.args, None)
        one = ["default", "273eb2", "Primary"]
        two = ["calendar-7", "8080FF", "Shared"]
        for invalid in (
            [two],
            [one, one],
            [one, ["contacts", "123456", "Invalid"]],
            [["default", "red", "Name"]],
            [["default", "123456", "Bad\nline"]],
        ):
            with self.assertRaises(SystemExit):
                setup.switch_calendar(cfg, True, invalid)
        stop.assert_not_called()
        setup.switch_calendar(cfg, True, [one, two])
        updated = json.loads(self.config.read_text())
        with patch.object(setup.os, "getgrouplist", return_value=[]):
            self.assertEqual(setup.worker(cfg), setup.worker(updated))
        flags = setup.worker_flags(updated)
        self.assertEqual(
            flags,
            [
                "--calendar-profile",
                "default",
                "273EB2",
                "Primary",
                "--calendar-profile",
                *two,
            ],
        )
        self.assertEqual(setup.pair_command(updated, "phone", True, True)[-8:], flags)
        self.assertNotIn(
            "--calendar-profile", setup.pair_command(updated, "old", False, False)
        )
        self.assertIn("Shared #8080FF", setup.services(updated))
        setup.switch_calendar(updated, False)
        self.assertEqual(json.loads(self.config.read_text()), cfg)

    def test_upgrade_preserves_origin_and_device_directory(self):
        self.calendar_config()
        self.mock("has_route").return_value = True
        self.mock("running").return_value = True
        stop = self.mock("stop")
        cfg = setup.setup(self.args, None)
        with self.assertRaises(SystemExit):
            setup.pair_command(cfg, "iphone", True, True)
        setup.switch_calendar(cfg, True)
        upgraded = json.loads(self.config.read_text())
        self.assertEqual(upgraded, dict(cfg, calendar=True))
        stop.assert_called_once_with(cfg, keep_route=True)
        self.assertEqual(setup.worker_flags(upgraded), ["--calendar", "default"])
        self.assertEqual(setup.worker_flags(cfg), ["--contacts-only"])
        with patch.object(setup.os, "getgrouplist", return_value=[]):
            self.assertEqual(setup.worker(cfg), setup.worker(upgraded))
        cmd = setup.pair_command(upgraded, "iphone", True, True)
        self.assertIn("--grant-calendar", cmd)
        self.assertNotIn("--url", cmd)
        self.assertNotIn(
            "--grant-calendar", setup.pair_command(upgraded, "pixel", False, False)
        )
        setup.switch_calendar(upgraded, False)
        self.assertEqual(json.loads(self.config.read_text()), cfg)
        self.command.assert_not_called()

    def test_failed_switch_rolls_back(self):
        self.calendar_config()
        self.mock("running").return_value = True
        self.mock("has_route").return_value = True
        self.mock("stop")
        cfg = setup.setup(self.args, None)
        self.ready.side_effect = [SystemExit("failure"), None]
        with self.assertRaises(SystemExit):
            setup.switch_calendar(cfg, True)
        self.assertEqual(json.loads(self.config.read_text()), cfg)
        self.ready.assert_called_with(cfg, True, 45)
        self.command.assert_not_called()

    def test_fresh_dual_setup(self):
        self.calendar_config()
        self.mock("has_route").return_value = True
        self.args.with_calendar = True
        cfg = setup.setup(self.args, None)
        self.assertTrue(cfg["calendar"])
        self.args.with_calendar = False
        self.assertEqual(setup.setup(self.args, cfg), cfg)

    def test_no_contacts_no_publication(self):
        self.source.write_text('{"backend":"protonlite","protonlite":{}}')
        with self.assertRaises(SystemExit):
            setup.setup(self.args, None)
        self.assertFalse(self.config.exists())
        self.ts.assert_not_called()

    def test_private_never_touches_tailscale(self):
        self.args.private, self.args.funnel = True, False
        self.args.url = "https://dav.example.org/"
        cfg = setup.setup(self.args, None)
        self.assertEqual(cfg["url"], self.args.url.rstrip("/"))
        self.ts.assert_not_called()
        self.command.assert_not_called()
        self.args.url = "http://dav.example.org"
        with self.assertRaises(SystemExit):
            setup.setup(self.args, None)

    def test_local_failure_cannot_publish(self):
        self.mock("has_route").return_value = False
        self.ready.side_effect = SystemExit("unavailable")
        with self.assertRaises(SystemExit):
            setup.setup(self.args, None)
        self.command.assert_not_called()

    def test_rollback_only_new_route(self):
        route = self.mock("has_route")
        for existing in (True, False):
            route.side_effect = [existing, existing, True, True]
            self.ready.side_effect = [None, SystemExit("wrong https endpoint")]
            with self.assertRaises(SystemExit):
                setup.setup(self.args, None)
            if existing:
                self.command.assert_not_called()
            else:
                self.command.assert_called_with(
                    setup.TS, "funnel", "--https=443", "off"
                )

    def test_route_ownership(self):
        host = "box.test.ts.net:443"
        handlers = {"/": {"Proxy": setup.TARGET}}
        data = {"Web": {host: {"Handlers": handlers}}, "AllowFunnel": {host: True}}
        with patch.object(
            setup.subprocess, "check_output", side_effect=lambda *_: json.dumps(data)
        ):
            self.assertTrue(setup.has_route(self.url))
            handlers["/other"] = {"Proxy": "http://localhost:1234"}
            with self.assertRaises(SystemExit):
                setup.has_route(self.url)
            handlers.clear()
            handlers["/"] = {"Proxy": "http://localhost:5232"}
            with self.assertRaises(SystemExit):
                setup.has_route(self.url)

    def test_worker_is_unprivileged_and_pairing_is_isolated(self):
        with patch.object(setup.os, "getgrouplist", return_value=[456]):
            cfg = {"uid": 123, "account": "example", "funnel": False}
            args, settings = setup.worker(cfg, "--contacts-only")
            self.assertEqual(settings["user"], 123)
            self.assertNotIn("--allow-delete", args)
            other, _ = setup.worker(dict(cfg, funnel=True), "--contacts-only")
            self.assertNotEqual(args, other)

    def test_health_runs_as_bot_and_matches_the_active_worker(self):
        cfg = {"uid": 123, "account": "example", "funnel": True}
        marker = "a" * 32
        self.ready.return_value = marker
        with (
            patch.object(setup.os, "getgrouplist", return_value=[456]),
            patch.object(setup.subprocess, "run") as run,
        ):
            setup.show_health(cfg)
            self.ready.assert_called_once_with(cfg, False)
            argv = run.call_args.args[0]
            self.assertEqual(argv[-2:], ["--report-health", marker])
            self.assertEqual(run.call_args.kwargs["user"], 123)
            self.assertNotIn("example", argv)
            self.ready.return_value = "--revoke"
            with self.assertRaises(SystemExit):
                setup.show_health(cfg)
            run.assert_called_once()


class Health(unittest.TestCase):
    def test_managers(self):
        with (
            patch.object(setup, "SYSTEMD", True),
            patch.object(setup, "command") as run,
        ):
            setup.start()
            run.assert_called_with("systemctl", "enable", "--now", setup.UNIT)
        with (
            patch.object(setup, "SYSTEMD", False),
            patch.object(setup, "running", return_value=False),
            patch.object(setup, "daemon") as run,
        ):
            setup.start()
            run.assert_called_once_with(setup.CLI, "--run")

    def test_probe_must_match_every_path(self):
        cfg = {"url": "https://dav.example.org", "funnel": True}
        with (
            patch.object(setup, "running", return_value=True),
            patch.object(setup, "probe") as probe,
        ):
            probe.side_effect = ["abc", "abc", "wrong"]
            with self.assertRaises(SystemExit):
                setup.ready(cfg, True)
            probe.side_effect = ["abc"] * 4
            setup.ready(cfg, True)
            probe.assert_called_with(cfg["url"], path="/.well-known/caldav")
