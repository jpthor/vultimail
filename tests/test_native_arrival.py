"""Offline comparison of native and fallback arrival scans on synthetic pages."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

try:
    from protonlite import _blood
except ImportError:
    _blood = None


@unittest.skipUnless(_blood and _blood.available(), "build the native owner SDK first")
class NativeArrival(unittest.TestCase):
    def setUp(self):
        from protonlite_provider.provider import ProtonProvider

        self.rows = []
        client = Mock()
        client.list_messages.return_value = self.rows
        client.read_message.side_effect = lambda ident, decrypt: next(
            row for row in self.rows if row.id == ident
        )
        self.provider = ProtonProvider(
            client,
            {
                "grants": ["content"],
                "folders": ["INBOX"],
                "blocked_senders": ["blocked@example.invalid"],
            },
        )

    def populate(self, count):
        self.rows[:] = [
            SimpleNamespace(
                id=f"id{i}",
                subject=f"Subject {i}",
                text="Body needle",
                time=123,
                unread=True,
                labels=["0"],
                sender=SimpleNamespace(address="sender@example.invalid"),
            )
            for i in reversed(range(count))
        ]

    def compare(self, limit=10, **options):
        read = self.provider.client.read_message
        read.reset_mock()
        with patch.object(_blood, "available", return_value=False):
            expected = self.provider.mail("INBOX", limit, False, **options)
        reads = read.call_args_list
        read.reset_mock()
        with patch.object(_blood, "call", wraps=_blood.call) as calls:
            actual = self.provider.mail("INBOX", limit, False, **options)
        self.assertEqual(actual, expected)
        self.assertEqual(read.call_args_list, reads)
        plans = [c.kwargs for c in calls.call_args_list if c.args == ("arrival.plan",)]
        self.assertEqual(len(plans), 1)
        for private in ("Subject ", "Body needle", options.get("after_id", "unused")):
            self.assertNotIn(private, repr(plans))
        return actual

    def rejected(self, error, **options):
        for native in (False, True):
            with (
                patch.object(_blood, "available", return_value=native),
                self.assertRaises(error),
            ):
                self.provider.mail("INBOX", 10, False, **options)

    def test_empty_then_batch_and_continue(self):
        cursor = self.compare()["cursor"]
        self.populate(4)
        self.rows[0].sender.address = "blocked@example.invalid"
        first = self.compare(limit=2, after_id=cursor)
        self.assertTrue(first["more_new"])
        self.assertEqual(
            [m["Subject"] for m in first["messages"]], ["Subject 0", "Subject 1"]
        )
        last = self.compare(after_id=first["cursor"])
        self.assertEqual([m["Subject"] for m in last["messages"]], ["Subject 2"])
        self.assertNotIn("blocked@example.invalid", repr(last))
        self.assertEqual(self.compare(after_id=last["cursor"])["messages"], [])

    def test_stale_and_wrong_scope(self):
        empty = self.compare()["cursor"]
        self.populate(2)
        self.rejected(ValueError, after_id=self.provider.handle("INBOX", "EMPTY"))
        self.rejected(ValueError, after_id=self.provider.handle("INBOX", "gone"))
        other = self.provider.handle(("arrival", "Archive"), "id0")
        self.rejected(PermissionError, after_id=other)
        self.populate(100)
        self.rejected(ValueError, after_id=empty)
        self.assertTrue(self.compare()["more_pages"])

    def test_scan_budget(self):
        self.populate(21)
        self.rows[5].sender.address = "blocked@example.invalid"
        search = {"query": "needle", "full_text": True, "offset": 3}
        self.assertEqual(self.compare(**search)["next_offset"], 13)
        self.assertEqual(self.provider.client.read_message.call_count, 9)
        self.assertEqual(self.compare(limit=2, **search)["next_offset"], 5)
        search["offset"] = 13
        self.assertNotIn("next_offset", self.compare(**search))

    def test_metadata(self):
        self.provider.policy["grants"] = []
        self.populate(100)
        result = self.compare()
        self.assertFalse(result["more_pages"])
        self.assertNotIn("cursor", result)
        self.assertNotIn("next_offset", result)
        self.rejected(ValueError, page=1)
