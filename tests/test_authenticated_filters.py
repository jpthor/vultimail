"""Real Blood owner and link-time HTTP fixture. No external accounts."""

import json
import unittest

import test_authenticated_mail as mail

RULE = {
    "ID": "rule-one",
    "Name": "Original",
    "Priority": 1,
    "Status": 1,
    "Version": 2,
    "Sieve": "stop;",
}
SECOND = {**RULE, "ID": "rule-two", "Name": "Other", "Priority": 2, "Status": 0}
SAVE = {
    "name": "Route",
    "field": "sender",
    "value": "fixture@example.invalid",
    "destination": "Folders/Filed",
    "enabled": True,
}
SCAN = {key: value for key, value in SAVE.items() if key not in ("name", "enabled")}
SCAN.update(folder="INBOX", page=0, limit=25)


@unittest.skipUnless(mail.MOCK, "requires a mock-linked owner")
class FilterTests(unittest.TestCase):
    setUp = mail.MailTests.setUp
    write = mail.MailTests.write
    request = mail.MailTests.request

    def begin(self, *grants):
        self.env["VM_FILTER_CAPTURE"] = "1"
        self.write("filters", Filters=[SECOND, RULE])
        self.write("folders", Labels=[{"Name": "Filed", "ID": "folder-id", "Type": 3}])
        self.write("labels", Labels=[])
        self.write("filter_check", Issues=[])
        self.write("filter_create", Filter={**RULE, "Name": "Route", "ID": "created"})
        self.write("filter_update", Filter={**RULE, "Name": "Route"})
        for f in (
            "filter_delete",
            "filter_disable",
            "filter_enable",
            "filter_order",
            "filter_backfill",
        ):
            self.write(f)
        mail.MailTests.start(self, *grants)

    def capture(self, name):
        return self.root / ("filter_" + name + ".request")

    def confirm(self, op, **fields):
        preview = self.request(op, **fields)
        self.assertTrue(preview["requires_confirmation"])
        return self.request(op, **fields, confirmation=preview["confirmation"])

    def test_list_and_create(self):
        self.begin("filters")
        listing = self.request("list_filters", limit=1, offset=0)
        self.assertTrue(listing["more"])
        self.assertEqual(listing["filters"][0]["name"], "Original")
        self.assertNotIn("rule-one", json.dumps(listing))
        preview = self.request("save_filter", **SAVE)
        self.assertFalse(self.capture("create").exists())
        self.assertEqual(preview["action"], "create")
        args = dict(SAVE, confirmation=preview["confirmation"])
        self.assertTrue(self.request("save_filter", **args)["saved"])
        data = json.loads(self.capture("create").read_bytes())
        self.assertEqual(data["Sieve"], preview["after"]["sieve"])
        self.assertIsNone(self.request("save_filter", **args))

    def test_change_then_remove(self):
        self.begin("filters")
        key = self.request("list_filters")["filters"][0]["filter_id"]
        self.assertTrue(self.confirm("save_filter", filter_id=key, **SAVE)["saved"])
        self.assertTrue(self.confirm("delete_filter", filter_id=key)["deleted"])
        self.assertTrue(self.capture("delete").exists())

    def test_grant_and_stale_destination(self):
        self.begin("filters")
        self.assertIsNone(self.request("backfill_filter", **SCAN))
        preview = self.request("save_filter", **SAVE)
        self.write("folders", Labels=[{"Name": "Filed", "ID": "different", "Type": 3}])
        self.assertIsNone(
            self.request("save_filter", **SAVE, confirmation=preview["confirmation"])
        )
        self.assertFalse(self.capture("check").exists())
        self.assertIsNone(self.request("save_filter", **dict(SAVE, name="bad\nname")))

    def test_changed_rules_and_bad_check(self):
        self.begin("filters")
        preview = self.request("save_filter", **SAVE)
        self.write("filters", Filters=[SECOND])
        self.assertIsNone(
            self.request("save_filter", **SAVE, confirmation=preview["confirmation"])
        )
        self.write("filter_check", Issues=["invalid"])
        self.assertIsNone(self.confirm("save_filter", **SAVE))
        self.assertFalse(self.capture("create").exists())

    def test_manage(self):
        self.begin("filters")
        ids = [x["filter_id"] for x in self.request("list_filters")["filters"]]
        for action, key in zip(("pause", "resume"), ids):
            self.assertTrue(
                self.confirm("manage_filter", action=action, filter_id=key, order=None)[
                    "updated"
                ]
            )
        self.assertIsNone(
            self.request("manage_filter", action="reorder", order=[ids[0]] * 2)
        )
        self.assertTrue(
            self.confirm("manage_filter", action="reorder", order=ids[::-1])["updated"]
        )
        self.assertEqual(
            json.loads(self.capture("order").read_bytes()),
            {"FilterIDs": ["rule-two", "rule-one"]},
        )

    def test_scan_then_separate_backfill(self):
        self.begin("filters", "folders", "content", "organize")
        scan = self.request("preview_filter_matches", **SCAN)
        self.assertEqual(scan["count_on_page"], 1)
        self.assertTrue(scan["enabled_rules_in_order"][0]["may_stop"])
        self.assertFalse(self.capture("backfill").exists())
        result = self.confirm("backfill_filter", **SCAN)
        self.assertTrue(result["complete"])
        self.assertEqual(
            json.loads(self.capture("backfill").read_bytes()),
            {"IDs": ["m1"], "LabelID": "folder-id"},
        )

    def test_no_permission(self):
        self.begin("content")
        self.assertIsNone(self.request("list_filters"))
        self.assertIsNone(self.request("save_filter", **SAVE))
