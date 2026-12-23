"""Synthetic connector and offline encrypted archive tests. No live services."""

import contextlib
import io
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cryptography.exceptions import InvalidTag

import vultimail_backup as backup

ACCOUNT = "owner@example.test"
OWNER = "0" * 64
IDENTITY = "a" * 64
DATES = ["2027-01-01", "2027-02-03"]
CARD = "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:card\r\nFN:Private\r\nTEL:+61400000000\r\nEND:VCARD\r\n"
EVENT = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:event\r\nSUMMARY:Private\r\n"
    "DTSTART:20270122T090000Z\r\nDTEND:20270122T100000Z\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
)


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.key = self.base / "secret.key"
        self.path = self.base / "snapshot.vmb"
        backup.write_new(self.key, backup.AESGCM.generate_key(bit_length=256))
        self.cipher = backup.cipher(self.key)
        self.snapshot = {"records": {"contacts": [CARD], "default": [EVENT]}}
        backup.store(self.path, self.cipher, self.snapshot)

    def test_private_archive_and_byte_exact_extraction(self):
        self.assertNotIn(b"Private", self.path.read_bytes())
        self.assertEqual(self.path.stat().st_mode & 0o077, 0)
        with backup.private_file(self.path) as stream:
            snapshot, digest = backup.load(stream, self.cipher)
        self.assertEqual(snapshot, self.snapshot)
        self.assertEqual(len(digest), 64)
        output = self.base / "recovered"
        backup.extract(snapshot, output)
        self.assertEqual((output / "1-contacts.vcf").read_bytes(), CARD.encode())
        self.assertEqual((output / "2-default.ics").read_bytes(), EVENT.encode())
        with self.assertRaises(FileExistsError):
            backup.extract(snapshot, output)
        with self.assertRaises(FileExistsError):
            backup.write_new(self.key, b"overwritten")
        with self.assertRaises(FileExistsError):
            backup.store(self.path, self.cipher, {})

    def test_permissions_symlinks_and_corruption(self):
        link = self.base / "symbolic"
        link.symlink_to(self.key)
        with self.assertRaises(OSError):
            backup.cipher(link)
        self.key.chmod(0o644)
        with self.assertRaises(ValueError):
            backup.cipher(self.key)
        data = bytearray(self.path.read_bytes())
        data[-1] ^= 1
        with self.assertRaises(InvalidTag):
            backup.load(io.BytesIO(data), self.cipher)


class RestoreTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cards = {"c": CARD}
        self.events = {"e": EVENT}
        self.calls = []
        self.owner = OWNER
        self.identity = IDENTITY
        self.output = io.StringIO()
        redirect = contextlib.redirect_stdout(self.output)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    async def call(self, operation, **kw):
        self.calls.append((operation, kw))
        if operation == "check_contact_account":
            return {"matches": kw["address"] == ACCOUNT, "account_identity": self.owner}
        if operation == "list_calendars":
            return {
                "account_identity": self.owner,
                "connected": True,
                "selected_only": True,
                "calendars": ["default"],
                "identities": {"default": self.identity},
            }
        if operation == "list_contact_records":
            # Export omits phone-only contacts.
            if kw.get("export"):
                return {"items": []}
            return {
                "items": [{"contact_id": k} for k in self.cards],
                "total": len(self.cards),
                "more": False,
            }
        if operation in ("list_events", "read_event", "save_event"):
            self.assertEqual(kw["calendar_identity"], self.identity)
        if operation == "list_events":
            return {"items": [{"event_id": k} for k in self.events], "more": False}
        if operation in ("read_event", "read_contact"):
            rows = self.events if operation == "read_event" else self.cards
            return {"path": kw["path"], "etag": "snapshot", "content": rows[kw["path"]]}
        if operation == "save_contact":
            self.assertEqual(set(kw), {"vcard"})
            self.cards["created"] = kw["vcard"]
            return {"path": "created"}
        if operation == "save_event":
            self.assertEqual(set(kw), {"icalendar", "calendar", "calendar_identity"})
            self.events["created"] = kw["icalendar"]
            return {"path": "created"}
        self.fail(operation)

    def writes(self):
        return [op for op, _ in self.calls if op.startswith("save_")]

    async def capture(self):
        return await backup.capture(self.call, ACCOUNT, ["default"], DATES)

    async def restore(self, source, approval=None, only=None):
        await backup.restore(
            self.call, source, "digest", ACCOUNT, ["default"], only or set(), approval
        )
        self.assertNotIn("Private", self.output.getvalue())
        token = re.search(r"--apply ([0-9a-f]{64})", self.output.getvalue())
        return token[1] if token else None

    async def test_repeat_handles_and_missing_export(self):
        snapshot = await self.capture()
        self.assertEqual(snapshot["records"], {"contacts": [CARD], "default": [EVENT]})
        pages = [args for op, args in self.calls if op == "list_events"]
        self.assertEqual(pages[0]["end"], "20270201T000000Z")
        self.assertEqual(pages[1]["start"], pages[0]["end"])
        self.assertEqual(pages[1]["end"], "20270203T000000Z")
        self.assertEqual([op for op, _ in self.calls].count("read_event"), 1)
        self.assertFalse(self.writes())

    async def test_export_and_handle_preservation(self):
        async def exported(op, **kw):
            if kw.get("export"):
                return {"items": [{"contact_id": "c", "content": CARD}] * 2}
            return await self.call(op, **kw)

        inventory = await backup.contacts(
            exported, {"contacts": OWNER}, with_handles=True
        )
        self.assertEqual(inventory, self.cards)
        self.assertNotIn("read_contact", [op for op, _ in self.calls])

    async def test_only_selected_records_can_be_created(self):
        snapshot = await self.capture()
        self.events.clear()
        self.cards.clear()
        token = await self.restore(snapshot, only={2})
        with self.assertRaises(ValueError):
            await self.restore(snapshot, token, {1})
        self.assertFalse(self.writes())
        await self.restore(snapshot, token, {2})
        self.assertEqual(self.writes(), ["save_event"])
        self.assertFalse(self.cards)

    async def test_restore_only_missing_with_confirmation_and_readback(self):
        snapshot = await self.capture()
        self.cards.clear()
        self.events.clear()
        token = await self.restore(snapshot)
        self.assertIsNotNone(token)
        self.assertFalse(self.writes())
        with self.assertRaises(ValueError):
            await self.restore(snapshot, "wrong")
        self.assertFalse(self.writes())
        await self.restore(snapshot, token)
        self.assertEqual(self.writes(), ["save_contact", "save_event"])
        self.assertEqual(self.cards, {"created": CARD})
        self.assertEqual(self.events, {"created": EVENT})
        self.assertEqual(self.calls[-1][0], "read_event")
        with self.assertRaises(ValueError):
            await self.restore(snapshot, token)
        self.assertEqual(len(self.writes()), 2)

    async def test_different_account_or_remapped_calendar_or_changed_inventory(self):
        snapshot = await self.capture()
        self.cards.clear()
        token = await self.restore(snapshot)
        self.owner = "f" * 64
        with self.assertRaises(ValueError):
            await self.restore(snapshot, token)
        self.owner = OWNER
        self.identity = "f" * 64
        with self.assertRaises(ValueError):
            await self.restore(snapshot, token)
        self.identity = IDENTITY
        self.events["e"] = EVENT.replace("Private", "Newer")
        with self.assertRaises(ValueError):
            await self.restore(snapshot, token)
        self.assertFalse(self.writes())

    async def test_changed_duplicates_and_attendee_events_are_preserved(self):
        snapshot = await self.capture()
        self.cards["c"] = CARD.replace("Private", "Newer")
        self.events.clear()
        for extra in (
            "ATTENDEE;CN=Name:mailto:person@example.test",
            "RRULE:FREQ=DAILY",
            "RECURRENCE-ID:20270101T120000Z",
            "BEGIN:VALARM\r\nEND:VALARM",
        ):
            snapshot["records"]["default"] = [
                EVENT.replace("END:VEVENT", extra + "\r\nEND:VEVENT")
            ]
            self.assertIsNone(await self.restore(snapshot))
        snapshot["records"]["default"] = [EVENT, EVENT]
        self.assertIsNone(await self.restore(snapshot))
        self.assertIn("duplicate", self.output.getvalue())
        self.assertIn("changed", self.output.getvalue())
        self.assertIn("manual", self.output.getvalue())
        self.assertFalse(self.writes())

    async def test_partial_write_failure_never_replayed(self):
        snapshot = await self.capture()
        self.cards.clear()
        self.events.clear()
        token = await self.restore(snapshot)

        async def fault(op, **kw):
            if op == "save_contact":
                await self.call(op, **kw)
                raise TimeoutError("delivery unknown")
            return await self.call(op, **kw)

        with self.assertRaises(TimeoutError):
            await backup.restore(
                fault, snapshot, "digest", ACCOUNT, ["default"], set(), token
            )
        self.assertEqual(self.writes(), ["save_contact"])

    async def test_partial_inventory_and_header_only_access_fail_closed(self):
        with self.assertRaises(ValueError):
            await backup.contact_index(
                AsyncMock(return_value={"items": [], "total": 1, "more": False})
            )
        session = AsyncMock()
        session.list_tools.return_value = SimpleNamespace(
            tools=[
                SimpleNamespace(name=name)
                for name in (
                    "capabilities",
                    "read_contact",
                    "check_contact_account",
                    "list_contact_records",
                )
            ]
        )
        session.call_tool.return_value = SimpleNamespace(
            isError=False,
            structuredContent={"backend": "protonlite", "read_only": True},
        )
        params = SimpleNamespace(command="create")
        with (
            patch.object(backup, "stdio_client") as client,
            patch.object(backup, "ClientSession") as factory,
        ):
            client.return_value.__aenter__.return_value = ()
            factory.return_value.__aenter__.return_value = session
            with self.assertRaises(ValueError):
                await backup.connect(params, ACCOUNT, [], None, None)
        server = client.call_args.args[0]
        self.assertEqual(server.command, "/usr/local/bin/vultimail-mcp")
        self.assertFalse(server.args)
        session.call_tool.assert_awaited_once_with(
            "capabilities", {"check_services": True}
        )
