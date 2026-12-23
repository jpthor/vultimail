"""Incremental DAV refresh, pinning and per-device grants (synthetic MCP)."""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

try:
    import radicale
except ModuleNotFoundError:
    radicale = None
else:
    import vultimail_dav as dav


@unittest.skipUnless(radicale, "DAV environment")
class Incremental(unittest.TestCase):
    def test_pixel_inventory(self):
        data = {str(n): ("a" * 64, f"card-{n}") for n in range(2969)}
        calls = []

        def call(name, **args):
            calls.append(name)
            if name == "read_contact":
                key = args["path"]
                return dict(path=key, content=data[key][1], etag="tag")
            size = 50 if args.get("export") else 500
            start = args["page"] * size
            rows = []
            for key in list(data)[start : start + size]:
                revision, content = data[key]
                rows.append(dict(contact_id=key, revision=revision, content=content))
            return dict(total=len(data), items=rows, more=start + size < len(data))

        def scan(now, old, expected):
            calls.clear()
            cache = {}
            with patch.object(dav.time, "monotonic", return_value=now):
                items = dict(dav.contact_inventory(call, previous=old, cache=cache))
            self.assertEqual(len(calls), expected)
            self.assertEqual(items, {key: value[1] for key, value in data.items()})
            return cache

        old = scan(1, {}, 66)
        old = scan(601, old, 6)
        data["0"] = ("b" * 64, "changed")
        del data["2"]
        data["new"] = ("c" * 64, "new")
        old = scan(1201, old, 8)
        data["4"] = (None, "no revision")
        old = scan(1801, old, 7)
        old = scan(2401, old, 7)
        scan(3601, old, 66)

    def test_missing_revision_and_stale_tags(self):
        def call(name, **args):
            if name == "list_contact_records":
                return dict(total=1, items=[dict(contact_id="one")], more=False)
            return dict(path="one", etag="new", content="fresh")

        old = {"one": ("a" * 64, 1, "stale")}
        self.assertEqual(
            dict(dav.contact_inventory(call, previous=old)), {"one": "fresh"}
        )
        with self.assertRaises(RuntimeError):
            list(
                dav.contact_inventory(
                    lambda *a, **k: dict(items=[], more=False, total=1), previous=old
                )
            )


@unittest.skipUnless(radicale, "DAV environment")
class Identity(unittest.IsolatedAsyncioTestCase):
    def test_prior_and_explicit_grants(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            devices = dav.Devices(state, managed=True)
            legacy = devices.enroll(
                "pixel", "user", calendar=True, aliases=["default", "calendar-2"]
            )
            devices.bind({"default": "a" * 64, "calendar-2": "b" * 64})
            second = devices.enroll("iphone", "user", calendar=True)
            self.assertIn("default", devices.match(legacy, "user"))
            new = dav.Devices(state, managed=True)
            new.bind({"default": "c" * 64, "calendar-2": "b" * 64})
            self.assertEqual(new.match(legacy, "user"), {"contacts", "calendar-2"})
            self.assertEqual(new.match(second, "user"), {"contacts"})
            dav.Devices(state, managed=True).set_calendars(
                "pixel", "user", ["default", "calendar-2"]
            )
            self.assertEqual(
                new.match(legacy, "user"), {"contacts", "default", "calendar-2"}
            )
            self.assertEqual(new.match(second, "user"), {"contacts"})
            self.assertNotIn("default", devices.match(legacy, "user"))

    async def test_missing_pin_cannot_start(self):
        session = AsyncMock()
        session.list_tools.return_value.tools = [
            SimpleNamespace(name=x)
            for x in dav.TOOLS | {"capabilities", "list_calendars"}
        ]
        caps = dict(
            backend="protonlite",
            read_only=False,
            grants=list(dav.GRANTS),
            status={"contacts": "connected", "calendar": "connected"},
        )

        async def respond(name, args):
            data = (
                caps
                if name == "capabilities"
                else dict(connected=True, calendars=["default"])
            )
            return SimpleNamespace(isError=False, structuredContent=data)

        session.call_tool.side_effect = respond
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises((PermissionError, KeyError)):
                await dav.checked(
                    session,
                    profiles=["default"],
                    devices=dav.Devices(Path(directory), managed=True),
                )

    def test_collection_binds_every_call(self):
        seen = []

        def call(name, **args):
            seen.append(args["calendar_identity"])

        call.calendar_pins = {"default": "a" * 64, "calendar-2": "b" * 64}
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        col = dav.Bridge(None, call, db, list(call.calendar_pins)).collections[
            "vulti/calendar-2"
        ]
        for tool in [
            "list_events",
            "save_event",
            "read_event",
            "update_event",
            "delete_event",
        ]:
            col.call(tool)
        self.assertEqual(seen, ["b" * 64] * 5)
