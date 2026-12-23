"""Offline duplicate review and merge tests."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as Item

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


class ContactTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.args = Item(
            command="review",
            account="owner@example.org",
            file=Path(tmp.name) / "private.review.json",
        )
        self.records = {
            "one": vcard("A", "0412 345 678"),
            "two": vcard("B", "0412 345 678", "EMAIL:a@example.org\r\n"),
        }
        self.writes = []
        self.stale = False
        await cleanup.cleanup(self.call, self.args)
        self.assertFalse(self.writes)
        self.assertEqual(self.args.file.stat().st_mode & 0o077, 0)
        text = self.args.file.read_text()
        self.report = json.loads(text)
        self.args.command = "apply"
        self.args.select = "1"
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
        self.fail(f"Unexpected operation {name}")

    def test_no_country_inference(self):
        for number in (
            "+61412345678",
            "0412345678",
            "04 234 5678",
            "0412 345 678 ext 5",
        ):
            self.records["two"] = vcard("B", number)
            report, _ = cleanup.plan(self.records, {"contacts": "a" * 64})
            self.assertEqual(report["entries"], [])
        self.assertEqual(
            self.report["entries"][0]["matches"], [["phone", "0412 345 678"]]
        )

    async def test_old_phone_review_rejected(self):
        self.args.select = "phones"
        with self.assertRaises(ValueError):
            await cleanup.cleanup(self.call, self.args)
        self.report["version"] = 1
        text = cleanup.dump(self.report)
        self.args.file.write_text(text)
        self.args.approve = cleanup.digest(text)
        self.args.select = "1"
        with self.assertRaises(ValueError):
            await cleanup.cleanup(self.call, self.args)
        self.assertFalse(self.writes)

    async def test_merge_selection(self):
        self.args.select = "1,2"
        with self.assertRaises(ValueError):
            await cleanup.cleanup(self.call, self.args)
        self.assertFalse(self.writes)
        self.args.select = "1"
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
        report, _ = cleanup.plan(self.records, {"contacts": "a" * 64})
        self.assertEqual(report["blocked_uids"], 1)
        self.assertEqual(report["entries"], [])
