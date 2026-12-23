"""Offline contact review, normalization and merge tests."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as Item

import phone_regions as numbers
import vultimail_cleanup as cleanup


def vcard(uid, phone, extra=""):
    return (
        "BEGIN:VCARD\r\nVERSION:3.0\r\nUID:"
        + uid
        + "\r\nFN:Person "
        + uid
        + "\r\nitem1.TEL;TYPE=CELL:"
        + phone
        + "\r\n"
        + extra
        + "END:VCARD\r\n"
    )


class RegionTests(unittest.TestCase):
    def test_local_and_travel(self):
        inputs = [
            ("0412 345 678", "+61412345678"),
            ("04 234 5678", "+97142345678"),
            ("0501234567", "+971501234567"),
            ("tel:0501234567;ext=3", "tel:+971501234567;ext=3"),
            ("+61 412 345 678", "+61 412 345 678"),
            ("+971501234567", "+971501234567"),
            ("000", "000"),
            ("999", "999"),
            ("555", "555"),
            ("0011442079460123", "0011442079460123"),
            ("(04) 234 5678 x6", "(04) 234 5678 x6"),
        ]
        for before, after in inputs:
            with self.subTest(before=before):
                saved = numbers.normalize_changes(
                    vcard("t", before), None, ["AU", "AE"]
                )
                self.assertEqual(saved, vcard("t", after))
                self.assertEqual(
                    numbers.normalize_changes(saved, None, ["AU", "AE"]), saved
                )

    def test_conflicting_or_unchanged(self):
        text = vcard("one", "0412345678", "ADR:;;;;;;United Arab Emirates\r\n")
        self.assertEqual(numbers.normalize_changes(text, None, ["AE", "AU"]), text)
        text = vcard("one", "0412345678")
        self.assertEqual(numbers.normalize_changes(text, None, ["FR", "AU"]), text)
        edited = text.replace("Person", "Alice")
        self.assertEqual(numbers.normalize_changes(edited, text, ["AU"]), edited)
        self.assertEqual(numbers.normalize_changes(text, None, ["AE"]), text)


class ContactTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.args = Item(
            command="review",
            regions=["AU", "AE"],
            account="owner@example.org",
            file=Path(tmp.name) / "private.review.json",
        )
        self.records = {
            "one": vcard("A", "0412 345 678"),
            "two": vcard("B", "+61412345678", "EMAIL:a@example.org\r\n"),
        }
        self.writes = []
        self.stale = False
        await cleanup.cleanup(self.call, self.args)
        self.assertFalse(self.writes)
        self.assertEqual(self.args.file.stat().st_mode & 0o077, 0)
        text = self.args.file.read_text()
        self.report = json.loads(text)
        self.args.command = "apply"
        self.args.select = "phones"
        self.args.approve = cleanup.digest(text)

    async def call(self, name, **args):
        if name == "check_contact_account":
            return {"matches": True, "account_identity": "f" * 64}
        if name == "list_contact_records":
            rows = [{"contact_id": k, "content": v} for k, v in self.records.items()]
            return {"items": rows, "total": len(rows), "more": False}
        if name == "read_contact":
            path = args["path"]
            return {
                "path": path,
                "content": self.records[path] + ("stale" if self.stale else ""),
                "etag": "tag",
            }
        self.writes.append(name)
        if name == "merge_contacts":
            self.assertEqual(args["target_etag"], "tag")
            self.assertEqual(args["source_etag"], "tag")
            self.assertEqual(args["target"], "two")
            return {"updated": True, "source_preserved": True}
        self.assertEqual(name, "save_contact")
        self.assertEqual(args["etag"], "tag")
        self.records[args["path"]] = args["vcard"]
        return {"path": args["path"]}

    async def test_review_and_apply(self):
        await cleanup.cleanup(self.call, self.args)
        self.assertEqual(self.writes, ["save_contact"])
        self.assertIn(":+61412345678", self.records["one"])
        with self.assertRaises(ValueError):
            await cleanup.cleanup(self.call, self.args)
        self.assertEqual(len(self.writes), 1)

    async def test_merge_selection(self):
        self.args.select = "1,2"
        with self.assertRaises(ValueError):
            await cleanup.cleanup(self.call, self.args)
        self.assertFalse(self.writes)
        self.args.select = "2"
        await cleanup.cleanup(self.call, self.args)
        self.assertEqual(self.writes, ["merge_contacts"])

    async def test_modified_and_stale(self):
        self.stale = True
        with self.assertRaises(ValueError):
            await cleanup.cleanup(self.call, self.args)
        self.stale = False
        self.args.file.write_text(self.args.file.read_text() + " ")
        with self.assertRaises(ValueError):
            await cleanup.cleanup(self.call, self.args)
        self.assertFalse(self.writes)

    def test_quarantine(self):
        self.records["three"] = self.records["one"]
        report, _ = cleanup.plan(self.records, ["AU", "AE"], {"contacts": "a" * 64})
        self.assertEqual(report["blocked_uids"], 1)
        self.assertEqual(report["entries"], [])
