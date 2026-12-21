import asyncio
import unittest
from unittest.mock import patch
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

from suite import DAV, register_dav

TAG = '"v1"'
EVENT = b"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:1234
DTSTART:20260712T160000Z
ORGANIZER:mailto:organizer@example.test
ATTENDEE;RSVP=TRUE:mailto:me@example.test
ATTENDEE:mailto:other@example.test
END:VEVENT
END:VCALENDAR
"""
BUSY = b"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VFREEBUSY
FREEBUSY:20260712T160000Z/20260712T170000Z
END:VFREEBUSY
END:VCALENDAR
"""


def card(name, phone):
    return f"""BEGIN:VCARD
VERSION:4.0
FN:{name}
UID:{name}
EMAIL:test@example.test
TEL:{phone}
END:VCARD
""".encode()


class Management(unittest.TestCase):
    def setUp(self):
        def config(name):
            return {
                "url": "http://127.0.0.1:8080/" + name + "/",
                "username": "test",
                "password": "private",
                "write": True,
                "delete": True,
            }

        self.services = {
            name: config(name) for name in ("calendar", "contacts", "drive")
        }
        self.services["calendar"].update(
            calendars={"work": config("work")["url"]}, attendees=["me@example.test"]
        )
        self.services["drive"].update(
            trash_folder="Trash",
            versions_folder="History",
            shares={"team": config("team")},
            delete_directories=True,
        )
        self.host = FastMCP("test")
        register_dav(self.host, {"dav": self.services})
        self.files = {
            "a.vcf": card("A", "1234567"),
            "b.vcf": card("B", "2222222"),
            "a.ics": EVENT,
            "a.bin": b"original",
        }
        self.calls = []

        def request(api, method, path="", body=b"", headers=None, collection=False):
            self.calls.append((api.base, method, path, body, headers, collection))
            if method == "REPORT":
                return BUSY, TAG
            if method == "GET":
                return self.files[path], TAG
            if method == "PUT":
                self.files[path] = body
            return b"", TAG

        def listing(api, path="", **kwargs):
            names = (
                ["a.vcf", "b.vcf"] if api.service == "contacts" else ["a.bin", "sub"]
            )
            if "exact" in kwargs:
                names = [kwargs["exact"]]
            return {
                "items": [
                    {"path": n, "collection": n == "sub", "etag": TAG} for n in names
                ],
                "more": False,
            }

        for method, func in [("request", request), ("listing", listing)]:
            mock = patch.object(DAV, method, func)
            mock.start()
            self.addCleanup(mock.stop)

    def call(self, name_, **kw):
        return asyncio.run(self.host.call_tool(name_, kw))[1]

    def test_calendars(self):
        self.assertEqual(self.call("list_calendars")["calendars"], ["default", "work"])
        self.call("read_event", path="a.ics", calendar="work")
        self.assertEqual(self.calls[-1][0], "/work/")
        params = dict(start="20260712T000000Z", end="20260713T000000Z")
        result = self.call("check_availability", **params)
        self.assertIn("VFREEBUSY", result["freebusy"])
        with self.assertRaises(ToolError):
            self.call("check_availability", **params, calendar="bad")
        self.services["calendar"]["calendars"]["other"] = "http://127.0.0.1:8888/"
        with self.assertRaises(ToolError):
            self.call("read_event", path="a.ics", calendar="other")
        with patch.object(DAV, "request", return_value=(EVENT, TAG)), self.assertRaises(
            ToolError
        ):
            self.call("check_availability", **params)

    def test_rsvp(self):
        fields = dict(
            path="a.ics", response="accepted", attendee="me@example.test", etag=TAG
        )
        for kw in (
            dict(etag='"stale"'),
            dict(attendee="other@example.test"),
            dict(response="invalid"),
        ):
            with self.assertRaises(ToolError):
                self.call("rsvp_event", **{**fields, **kw})
        self.assertFalse(any(c[1] == "PUT" for c in self.calls))
        self.call("rsvp_event", **fields)
        self.assertIn(b"PARTSTAT=ACCEPTED", self.files["a.ics"])
        self.assertIn(b"ATTENDEE:mailto:other@example.test", self.files["a.ics"])
        self.assertEqual(self.calls[-1][4]["If-Match"], TAG)

    def test_contacts(self):
        self.assertEqual(
            self.call("find_duplicate_contacts")["matches"],
            [{"field": "email", "paths": ["a.vcf", "b.vcf"]}],
        )
        params = dict(target="a.vcf", source="b.vcf", source_etag=TAG, target_etag=TAG)
        with self.assertRaises(ToolError):
            self.call("merge_contacts", **{**params, "source_etag": '"old"'})
        self.call("merge_contacts", **params)
        self.assertIn(b"TEL:2222222", self.files["a.vcf"])
        self.assertIn(b"UID:A", self.files["a.vcf"])
        self.assertEqual(self.files["a.vcf"].count(b"EMAIL:"), 1)
        self.assertEqual(self.files["b.vcf"], card("B", "2222222"))

    def test_groups(self):
        params = dict(path="a.vcf", name="Friends", members=["me@example.test"])
        with self.assertRaises(ToolError):
            self.call("save_contact_group", etag=TAG, **params)
        with self.assertRaises(ToolError):
            self.call("save_contact_group", **{**params, "name": "bad\nUID:evil"})
        self.call("save_contact_group", **params)
        self.assertEqual(self.calls[-1][4]["If-None-Match"], "*")
        self.assertEqual(
            self.call("list_contact_groups")["groups"][0]["members"],
            ["mailto:me@example.test"],
        )

    def test_transfer(self):
        for tool in ("copy_directory", "move_directory"):
            self.call(tool, path="sub", destination="new", etag=TAG)
            self.assertTrue(self.calls[-1][5])
            self.assertEqual(self.calls[-1][4]["Overwrite"], "F")
            for dest in ("sub/nested", "../escape", "/other"):
                with self.assertRaises(ToolError):
                    self.call(tool, path="sub", destination=dest, etag=TAG)
        with self.assertRaises(ToolError):
            self.call("delete_directory", path="sub", etag=TAG, confirm_path="wrong")
        self.call("delete_directory", path="sub", etag=TAG, confirm_path="sub")
        self.assertEqual(self.calls[-1][1], "DELETE")
        self.assertEqual(self.calls[-1][4]["If-Match"], TAG)

    def test_recovery(self):
        trash = self.call("trash_drive_item", path="a.bin", etag=TAG)["path"]
        self.assertTrue(trash.startswith("Trash/"))
        self.call("restore_drive_item", path=trash, destination="other.bin", etag=TAG)
        self.assertEqual(self.calls[-1][1], "MOVE")
        snapshot = self.call("snapshot_file", path="a.bin", etag=TAG)["path"]
        self.assertTrue(snapshot.startswith("History/"))
        self.call(
            "restore_file_version", snapshot=snapshot, destination="restored", etag=TAG
        )
        self.assertEqual(self.calls[-1][1], "COPY")
        with self.assertRaises(ToolError):
            self.call(
                "restore_file_version", snapshot=trash, destination="restored", etag=TAG
            )

    def test_shares(self):
        self.assertEqual(self.call("list_share_destinations")["destinations"], ["team"])
        params = dict(path="a.bin", alias="team", filename="copy", etag=TAG)
        for kw in (
            dict(alias="other"),
            dict(filename="folder/file"),
            dict(etag='"stale"'),
        ):
            with self.assertRaises(ToolError):
                self.call("share_file", **{**params, **kw})
        self.assertFalse(self.calls)
        self.call("share_file", **params)
        self.assertEqual(self.calls[-1][:4], ("/team/", "PUT", "copy", b"original"))
        self.assertEqual(self.calls[-1][4]["If-None-Match"], "*")
        self.call("unshare_file", alias="team", filename="copy", etag=TAG)
        self.assertEqual(self.calls[-1][:3], ("/team/", "DELETE", "copy"))

    def test_read_only(self):
        for config in self.services.values():
            config["write"] = False
        host = FastMCP("readonly")
        register_dav(host, {"dav": self.services})
        tools = asyncio.run(host.list_tools())
        self.assertTrue(all(t.annotations.readOnlyHint for t in tools))
        self.assertNotIn("share_file", [t.name for t in tools])
