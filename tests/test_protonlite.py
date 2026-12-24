import asyncio
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
import sys
from types import SimpleNamespace as Row
from unittest.mock import Mock, patch

from mcp.server.fastmcp.exceptions import ToolError

import lite
import vultimail as vm
from deploy import owner

# Exercise the source distribution without adding the SDK to the worker environment.
(wheel,) = (Path(__file__).resolve().parents[1] / "vendor").glob("protonlite-*.whl")
with patch.object(sys, "path", [str(wheel), *sys.path]):
    from deploy import protonlite_service as service


def message(address, labels=("0",), unread=True):
    return Row(
        sender=Row(address=address),
        time=60,
        labels=labels,
        unread=unread,
        subject="Recent news",
        body="PRIVATE BODY",
        id="private-id",
    )


class Pilot(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        patcher = patch.object(lite, "SOCKET", self.root / "adapter.sock")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cfg = {
            "uid": os.getuid() or 1,
            "token": "a" * 64,
            "services": list(lite.SERVICES),
        }
        self.policy = dict(
            self.cfg,
            blocked_senders=["blocked@example.org", "@blocked.invalid"],
            drive_root="Approved",
            calendar_id="selected",
        )
        self.client = Mock()
        self.client.list_labels.return_value = []
        self.client.list_messages.return_value = [message("allowed@example.org")]
        self.client.list_contact_emails.return_value = [
            {"name": "Ana", "email": "ana@example.org", "contact_id": "private-id"}
        ]
        self.client.list_calendars.return_value = [{"ID": "selected"}]
        self.client.list_events.return_value = [
            Row(title="Test", start=10, end=20, full_day=False, description="private")
        ]
        self.client.drive.return_value.list_folder.return_value = [
            {"name": "Test", "type": "file", "size": 4, "id": "private-id"}
        ]
        self.reader = service.ProtonProvider(self.client, self.policy)
        self.server = service.Server(str(lite.SOCKET), service.Handler)
        self.server.token = self.cfg["token"]
        self.server.reader = self.reader
        self.addCleanup(self.server.server_close)
        threading.Thread(
            target=self.server.serve_forever, args=(0.01,), daemon=True
        ).start()
        self.addCleanup(self.server.shutdown)
        self.host = vm.configured_server(
            {"backend": "protonlite", "protonlite": self.cfg}
        )

    def call(self, operation, **kwargs):
        return asyncio.run(self.host.call_tool(operation, kwargs))[1]

    def expanded(self):
        self.cfg.update(
            grants=list(lite.GRANTS),
            folders=list(lite.LABELS),
            senders=["owner@example.org"],
        )
        self.policy.update(self.cfg)
        self.host = vm.configured_server(
            {"backend": "protonlite", "protonlite": self.cfg}
        )

    def test_invitation_routing(self):
        def actions():
            return self.call("capabilities")["service_permissions"]["calendar"]["invitation_actions"]

        self.assertEqual(actions(), [])
        self.expanded()
        self.assertEqual(actions(), ["create_event", "update_event", "save_event", "delete_event"])
        common = dict(attendees=["guest@example.org"], sender="owner@example.org")
        times = dict(title="Test", start="20261222T100000Z", end="20261222T110000Z")
        schedule = Mock(return_value={"requires_confirmation": True})
        modules = {"calendar_invites": Row(schedule=schedule)}
        with patch.dict(sys.modules, modules):
            for tool, required in (
                ("create_event", times),
                ("update_event", dict(event_id="reviewed", snapshot="current")),
                ("save_event", dict(icalendar="content")),
                ("delete_event", dict(event_id="reviewed", snapshot="current")),
            ):
                reply = self.call(tool, **required, **common)
                self.assertTrue(reply["requires_confirmation"])
                self.assertEqual(schedule.call_args.kwargs["action"], tool)
                self.assertEqual(schedule.call_args.kwargs["fields"]["attendees"], common["attendees"])
                with self.assertRaises(ToolError):
                    self.call(tool, **required, attendees=common["attendees"], sender="unapproved@example.org")
            self.client.create_event.return_value = {"id": "event"}
            self.assertTrue(self.call("create_event", **times)["created"])
            self.assertNotIn("attendees", self.client.create_event.call_args.kwargs)
            self.assertEqual(schedule.call_count, 4)
            self.client.send.assert_not_called()

    def test_native_poll_and_forward(self):
        self.expanded()
        cursor = self.call("search_emails")["cursor"]
        newer = message("first@example.org")
        newer.id = "first"
        latest = message("second@example.org")
        latest.id = "second"
        self.client.list_messages.return_value[:0] = [latest, newer]
        head = self.call("search_emails", limit=1)
        tail = self.call("search_emails", offset=head["next_offset"])
        self.assertEqual(tail["messages"][0]["From"], "first@example.org")
        first = self.call("search_emails", after_id=cursor, limit=1)
        self.assertTrue(first["more_new"])
        self.assertEqual(first["messages"][0]["From"], "first@example.org")
        wake = self.call(
            "wait_for_verification_email",
            sender="second@example.org",
            after_id=first["cursor"],
        )
        self.assertTrue(wake["arrived"])
        self.assertNotIn("Subject", wake)
        with self.assertRaises(ToolError):
            self.call("search_emails", after_id=cursor, folder="Trash")
        self.client.list_messages.return_value = [latest]
        with self.assertRaises(ToolError):
            self.call("search_emails", after_id=cursor)
        latest.text = "reviewed"
        self.client.read_message.return_value = latest
        self.call(
            "save_draft",
            sender="owner@example.org",
            recipients=["test@example.org"],
            subject="Fwd",
            body="Hello",
            forward_id=wake["cursor"],
        )
        self.assertIn("reviewed", self.client.save_draft.call_args.kwargs["body"])
        self.assertEqual(self.client.save_draft.call_args.kwargs["attachments"], [])

    def test_owner_inventory_only_returns_calendar_metadata(self):
        self.client.list_calendars.return_value = [
            {"ID": "old", "Name": "Archive", "Owner": {"Email": "a@example.org"}, "Members": ["private"]},
            {"ID": "shared", "Name": "Team", "Owner": "owner@example.org"},
            {"ID": "new", "Name": "Mine"},
        ]
        with patch.object(service.provider, "account_id", return_value="account"):
            data = service.calendar_inventory(self.client)
        self.assertEqual(data["user_id"], "account")
        self.assertEqual([c["owner"] for c in data["calendars"]], ["a@example.org", "owner@example.org", None])
        self.assertNotIn("Members", data["calendars"][0])
        self.client.list_events.assert_not_called()

    def test_body_search_and_calendar_scopes(self):
        self.expanded()
        row = self.client.list_messages.return_value[0]
        row.text = "body-only match"
        row.to = []
        row.cc = []
        row.attachments = []
        self.client.read_message.return_value = row
        found = self.call("search_emails", query="body-only", full_text=True)[
            "messages"
        ]
        self.assertEqual(len(found), 1)
        self.call(
            "save_draft",
            sender="owner@example.org",
            recipients=["test@example.org"],
            subject="Fwd",
            body="FYI",
            forward_id=found[0]["message_id"],
            forward_as_message=True,
        )
        attachment = self.client.save_draft.call_args.kwargs["attachments"][0]
        self.assertEqual(attachment["mime"], "message/rfc822")
        self.assertIn(b"body-only", attachment["data"])
        self.policy["calendars"] = {"calendar-2": "second"}
        self.client.list_calendars.return_value.append({"ID": "second"})
        self.client.list_events.return_value[0].id = "event"
        window = dict(start="20260101T000000Z", end="20260101T010000Z")
        key = self.call("list_events", calendar="calendar-2", **window)["items"][0][
            "event_id"
        ]
        self.assertEqual(self.reader.event_ref(key), ("second", "event"))
        with self.assertRaises(ToolError):
            self.call("list_events", calendar="other", **window)
        del self.policy["calendars"]["calendar-2"]
        with self.assertRaises(ToolError):
            self.call("get_event", event_id=key)

    def test_nested_drive_and_copy(self):
        self.expanded()
        drive = self.client.drive.return_value
        drive.list_folder.side_effect = lambda path: {
            "Approved": [dict(type="folder", size=0, name="one")],
            "Approved/one": [
                dict(type="file", size=1, name="test", link_id="file", revision_id="r")
            ],
        }[path]
        drive.download.return_value = ("test", "text/plain", b"x")
        row = self.call("search_files", query="test")["items"][0]
        self.assertEqual(row["path"], "one/test")
        self.assertEqual(
            self.call("list_files", folder="one")["items"][0]["file_id"], row["file_id"]
        )
        digest = self.call("download_file", path="one/test")["sha256"]
        self.call("copy_file", source="one/test", path="one/copy", sha256=digest)
        drive.upload.assert_called_once_with(
            "Approved/one", "copy", b"x", "application/octet-stream"
        )
        with self.assertRaises(ToolError):
            self.call("copy_file", source="one/test", path="outside", sha256="bad")
        self.policy["grants"] = ["download"]
        with self.assertRaises(ToolError):
            self.call("download_file", path="one/test")
        with self.assertRaises(ToolError):
            self.call("list_files", folder="one")

    def test_bound_calendars_and_account(self):
        self.expanded()
        self.policy.update(user_id="account", calendars={"calendar-2": "shared"})
        self.client.list_calendars.return_value.append({"ID": "shared"})
        inventory = self.call("list_calendars")
        primary = inventory["identities"]["default"]
        shared = inventory["identities"]["calendar-2"]
        self.assertNotEqual(primary, shared)
        self.assertNotIn("selected", str(inventory["identities"]))
        self.assertNotIn("identities", lite.call(self.cfg, "list_calendars"))
        self.client.api.get.return_value = {"Addresses": [{"Status": 1, "Email": "owner@example.org"}]}
        check = self.call("check_contact_account", address="owner@example.org")
        self.assertEqual(check["account_identity"], inventory["account_identity"])
        handle = self.reader.handle(("calendar", "calendar-2", "shared"), "sample")
        self.client.read_ical.return_value = "event", "tag"
        self.assertEqual(self.call("read_event", path=handle, calendar_identity=shared)["etag"], "tag")
        with self.assertRaises(ToolError):
            self.call("read_event", path=handle, calendar_identity=primary)
        self.policy["calendar_id"] = "replacement"
        self.client.list_calendars.return_value.append({"ID": "replacement"})
        with self.assertRaises(ToolError):
            self.call("save_event", icalendar="sample", calendar_identity=primary)
        self.client.save_ical.assert_not_called()

    def test_contact_revisions_are_opaque_and_optional(self):
        self.expanded()
        raw = {"ID": "sample", "ModifyTime": 1, "Name": "private"}
        self.client.api.get.return_value = {"Total": 1, "Contacts": [raw]}
        first = self.call("list_contact_records")["items"][0]
        self.assertNotIn("private", str(first))
        raw["ModifyTime"] += 1
        self.assertNotEqual(first["revision"], self.call("list_contact_records")["items"][0]["revision"])
        del raw["ModifyTime"]
        self.assertNotIn("revision", self.call("list_contact_records")["items"][0])

    def test_index_search(self):
        self.expanded()
        self.client.list_contact_emails.return_value.append(
            dict(contact_id="different", name="Ana", email="ANA@example.org")
        )
        groups = self.call("find_duplicate_contacts")["items"]
        self.assertEqual(groups[0]["count"], 2)
        self.assertNotIn("private-id", str(groups))
        self.client.list_events.return_value[0].id = "calendar-row"
        result = self.call(
            "search_events",
            start="20260101T000000Z",
            end="20260102T000000Z",
            query="tes",
        )
        self.assertEqual(result["items"][0]["title"], "Test")
        self.assertEqual(self.call("list_calendars")["calendars"], ["default"])

    def test_cleanup_exact_once_and_partial_failures(self):
        self.expanded()
        keep = message("blocked@example.org", ["3"])
        keep.id = "excluded"
        trash = message("user@example.org", ["3"])
        spam = message("user@example.org", ["4"])
        folders = {"3": [trash, keep], "4": [spam]}
        self.client.cleanup_rows.side_effect = lambda label: list(folders[label])

        def remove(label, ids):
            folders[label] = [r for r in folders[label] if r.id not in ids]

        self.client.delete_reviewed.side_effect = remove
        preview = self.call("empty_trash")
        self.assertEqual(preview["eligible"], 1)
        self.assertNotIn("private-id", str(preview))
        with self.assertRaises(ToolError):
            self.call("empty_spam", confirmation=preview["preview"])
        other = message("second@example.org", ["3"])
        other.id = "other"
        folders["3"].append(other)
        with self.assertRaises(ToolError):
            self.call("empty_trash", confirmation=preview["preview"])
        self.client.delete_reviewed.assert_not_called()
        fresh = self.call("empty_trash")
        done = self.call("empty_trash", confirmation=fresh["preview"])
        self.assertEqual(done["removed"], 2)
        self.assertEqual(folders["3"], [keep])
        self.assertEqual(folders["4"], [spam])
        self.client.delete_reviewed.assert_called_once_with(
            "3", ["other", "private-id"]
        )
        preview = self.call("empty_spam")
        self.client.delete_reviewed.side_effect = RuntimeError("ambiguous write")
        with self.assertRaises(ToolError):
            self.call("empty_spam", confirmation=preview["preview"])
        with self.assertRaises(ToolError):
            self.call("empty_spam", confirmation=preview["preview"])
        self.assertEqual(self.client.delete_reviewed.call_count, 2)
        self.assertFalse(self.client.empty_folder.called)

    def test_rsvp_and_busy(self):
        self.expanded()
        event = self.client.list_events.return_value[0]
        event.id = "event"
        bounds = dict(start="20260101T000000Z", end="20260101T010000Z")
        token = self.call("list_events", **bounds)["items"][0]["event_id"]
        self.client.rsvp_event.return_value = "ACCEPTED"
        args = dict(event_id=token, snapshot="tag", response="accepted")
        with self.assertRaises(ToolError):
            self.call("rsvp_event", attendee="other@example.org", **args)
        self.client.rsvp_event.assert_not_called()
        result = self.call("rsvp_event", attendee="owner@example.org", **args)
        self.assertEqual(result["response"], "ACCEPTED")
        self.client.rsvp_event.assert_called_once_with(
            "selected", "event", "owner@example.org", "accepted", "tag"
        )
        self.client.send.assert_not_called()
        self.client.busy_slots.return_value = [(1767225600, 1767227200)]
        self.assertFalse(self.call("check_availability", **bounds)["available"])
        self.client.busy_slots.side_effect = RuntimeError()
        with self.assertRaises(ToolError):
            self.call("check_availability", **bounds)

    def test_native_drive_management(self):
        self.expanded()
        self.policy["shares"] = {"team": "Published"}
        drive = self.client.drive.return_value
        tree = {"Approved": [], "Published": []}

        def add(folder, name, data=None):
            row = dict(
                name=name,
                type="folder" if data is None else "file",
                size=len(data or b""),
                link_id=f"id{len(tree)}x{len(tree[folder])}",
                revision_id="r",
            )
            tree[folder].append(row)
            if data is None:
                tree[folder + "/" + name] = []

        def move(path, destination, **kw):
            parent, leaf = path.rsplit("/", 1)
            row = next(r for r in tree[parent] if r["name"] == leaf)
            self.assertEqual(row["link_id"], kw["expected_link"])
            tree[parent].remove(row)
            row["name"] = kw["new_name"]
            tree[destination].append(row)

        drive.move.side_effect = move
        drive.list_folder.side_effect = lambda path: tree[path]
        drive.create_folder.side_effect = add
        drive.upload.side_effect = lambda folder, name, data, mime: add(
            folder, name, data
        )
        drive.download.return_value = ("a", "text/plain", b"x")
        self.call("upload_file", path="a", content_base64="eA==")
        tag = self.call("list_files")["items"][0]["etag"]
        self.call("share_file", path="a", etag=tag, alias="team", filename="published")
        shared = self.call("list_shared_files", alias="team")["items"][0]
        self.call(
            "unshare_file", alias="team", filename="published", etag=shared["etag"]
        )
        drive.trash.assert_called_once()
        self.call("snapshot_file", path="a", etag=tag)
        snapshot = self.call("list_file_versions", path="a")["items"][0]
        self.call(
            "restore_file_version",
            snapshot=snapshot["path"],
            destination="new",
            etag=snapshot["etag"],
        )
        self.call("trash_drive_item", path="a", etag=tag)
        recovery = self.call("list_drive_trash")["items"][0]
        self.call(
            "restore_drive_item",
            path=recovery["path"],
            destination="a",
            etag=recovery["etag"],
        )
        self.call("create_directory", path="dir")
        directory = self.call("list_files", query="dir")["items"][0]
        self.call(
            "copy_directory", path="dir", destination="other", etag=directory["etag"]
        )
        self.assertIn("Approved/other", tree)
        with self.assertRaises(ToolError):
            self.call(
                "delete_directory",
                path="dir",
                etag=directory["etag"],
                confirm_path="different",
            )
        drive.delete_child.assert_not_called()
        self.call(
            "delete_directory", path="dir", etag=directory["etag"], confirm_path="dir"
        )
        drive.delete_child.assert_called_once()

    def test_folders_and_group_operations(self):
        self.expanded()
        label = {"Name": "Team", "Type": 1, "ID": "label"}
        self.client.list_labels.side_effect = [[], [label]]
        self.call("save_folder", name="Labels/Team")
        self.client.create_label.assert_called_once_with("Team", folder=False)
        group = dict(
            id="g", name="People", members={"a": "a@example.org"}, snapshot="reviewed"
        )
        self.client.contact_groups.return_value = ({"g": group}, {})
        self.client.save_contact_group.return_value = group
        token = self.call("list_contact_groups")["groups"][0]["path"]
        self.call(
            "save_contact_group",
            path=token,
            name="People",
            members=["a@example.org"],
            etag="reviewed",
        )
        self.client.save_contact_group.assert_called_once_with(
            "g", "People", ["a@example.org"], "reviewed"
        )

    def test_handles_and_moves(self):
        self.expanded()
        token = self.call("search_emails")["messages"][0]["message_id"]
        self.assertNotIn("private-id", token)
        row = message("allowed@example.org")
        row.text = "hello"
        row.attachments = [{"ID": "file", "Name": "t"}]
        self.client.read_message.return_value = row
        self.assertEqual(self.call("read_email", message_id=token)["body"], "hello")
        self.client.get_attachment.return_value = ("t", "text/plain", b"abc")
        self.assertEqual(
            self.call("download_attachment", message_id=token, number=1)["base64"],
            "YWJj",
        )
        self.assertEqual(
            self.client.get_attachment.call_args.kwargs["required_label"], "0"
        )
        self.assertEqual(
            self.call("read_attachment", message_id=token, number=1)["body"], "abc"
        )
        self.client.get_attachment.return_value = (
            "file",
            "application/octet-stream",
            b"x",
        )
        with self.assertRaises(ToolError):
            self.call("read_attachment", message_id=token, number=1)
        self.client.api.get.return_value = {
            "Counts": [{"LabelID": "0", "Total": 3, "Unread": 2}]
        }
        self.assertEqual(
            self.call("list_folders")["folders"][0]["counts"]["UNSEEN"], "2"
        )
        self.client.apply_label.return_value = 1
        self.call("delete_email", message_id=token)
        self.client.apply_label.assert_called_once_with("3", ["private-id"])
        for folder, ident in [
            ("Trash", token),
            ("INBOX", "private-id"),
            ("INBOX", "1:26"),
        ]:
            with self.assertRaises(ToolError):
                self.call("read_email", folder=folder, message_id=ident)
        for changed in [
            message("blocked@example.org"),
            message("a@example.org", ["3"]),
        ]:
            self.client.read_message.return_value = changed
            with self.assertRaises(ToolError):
                self.call("delete_email", message_id=token)
        self.assertEqual(self.client.apply_label.call_count, 1)
        self.assertFalse(self.client.empty_folder.called)

    def test_contact_write_error_redaction(self):
        self.expanded()
        error = type("APIError", (Exception,), {"status": 422, "code": 2001})
        self.client.save_vcard.side_effect = error("private provider message")
        with self.assertRaises(ToolError) as caught:
            self.call("save_contact", vcard="private vcard")
        self.assertIn("APIError, HTTP 422, Proton code 2001", str(caught.exception))
        self.assertNotIn("private", str(caught.exception))
        self.client.save_vcard.assert_called_once()

    def test_contact_validation_redaction(self):
        self.expanded()
        error = type("ProtonError", (Exception,), {})
        for reason, category in (
            ("Expected vCard with UID, version and name.", "ContactValidation"),
            ("Nested contact data is unsupported.", "ContactValidation"),
            ("Contact changed.", "ContactConflict"),
            ("Other private error", "ProtonError"),
        ):
            self.client.save_vcard.side_effect = error(reason)
            with self.assertRaisesRegex(ToolError, category) as caught:
                self.call("save_contact", vcard="private vcard")
            self.assertNotIn(reason, str(caught.exception))
            self.assertNotIn("private", str(caught.exception))

    def test_contact_inventory_diagnostics(self):
        self.expanded()
        for exc, reason in (
            (type("APIError", (Exception,), {"status": 503})("private"), "http-503"),
            (service.Deadline("private"), "timeout"),
            (TimeoutError("private"), "timeout"),
            (ConnectionError("private"), "connection"),
            (ValueError("private"), "provider"),
        ):
            self.client.api.get.side_effect = exc
            with self.assertRaisesRegex(ToolError, reason) as caught:
                self.call("list_contact_records", page=37, export=True)
            self.assertNotIn("private", str(caught.exception))

    def test_contact_throttle_diagnostics(self):
        self.expanded()
        error = type("APIError", (Exception,), {"status": 429, "retry_after": 45})
        self.client.api.get.side_effect = error("private data")
        with self.assertRaisesRegex(ToolError, "Contact read throttled .*45s") as caught:
            self.call("list_contact_records", page=37, export=True)
        self.assertNotIn("private", str(caught.exception))
        partial = type("ContactBatchError", (Exception,), {
            "failure": "APIError", "acknowledged": 9, "total": 10, "unconfirmed": [7],
            "status": 429, "retry_after": 42,
        })
        self.client.create_vcards.side_effect = partial("private data")
        with self.assertRaisesRegex(ToolError, "retry after 42s, 9/10 requests acknowledged, unconfirmed 7"):
            self.call("create_contacts", vcards=["private card"] * 100)

    def test_contact_deadlines_and_partial_results_are_distinct(self):
        self.expanded()
        partial = type("ContactBatchError", (Exception,), {
            "failure": "ReadTimeout", "acknowledged": 9, "total": 10,
        })
        for exc, expected in (
            (service.Deadline(), "Deadline"),
            (partial("private card"), "ReadTimeout, 9/10 requests acknowledged"),
        ):
            self.client.create_vcards.side_effect = exc
            with self.assertRaises(ToolError) as caught:
                self.call("create_contacts", vcards=["private card"] * 100)
            self.assertIn(expected, str(caught.exception))
            self.assertNotIn("private", str(caught.exception))
        self.assertEqual(self.client.create_vcards.call_count, 2)
        with patch.object(lite, "call", side_effect=TimeoutError("private card")):
            with self.assertRaisesRegex(ToolError, "SocketTimeout"):
                self.call("create_contacts", vcards=["one"])
        self.assertEqual(lite.operation_timeout("create_contacts", {}), 210)
        self.assertEqual(lite.operation_timeout("mail", {}), 40)

    def test_create_contacts_requires_all_import_grants(self):
        self.expanded()
        self.client.create_vcards.return_value = ["first", "second"]
        result = self.call("create_contacts", vcards=["a", "b"])
        self.assertEqual(result["paths"], [self.reader.handle("contacts", i) for i in ("first", "second")])
        for grant in ("contact_edit", "contact_create", "contact_details"):
            with patch.dict(self.policy, grants=[g for g in self.policy["grants"] if g != grant]):
                with self.assertRaises(ToolError):
                    self.call("create_contacts", vcards=["a"])
        self.client.create_vcards.assert_called_once_with(["a", "b"])

    def test_complete_contact_index(self):
        with self.assertRaises(PermissionError):
            service.contact_records(self.reader)
        self.expanded()
        self.client.api.get.return_value = {
            "Total": 2,
            "Contacts": [{"ID": "one"}, {"ID": "two"}],
        }
        page = self.call("list_contact_records")
        self.client.api.get.assert_called_once_with(
            "/contacts/v4/contacts", params={"Page": 0, "PageSize": 500}
        )
        self.assertFalse(page["more"])
        self.assertEqual(page["total"], 2)
        handles = [r["contact_id"] for r in page["items"]]
        self.assertEqual(handles, [self.reader.handle("contacts", k) for k in ("one", "two")])
        self.client.list_contact_emails.assert_not_called()
        self.client.api.get.return_value = {"Contacts": [{"ID": "two"}]}
        self.client.export_vcards.return_value = ["phone-only"]
        rows = self.call("list_contact_records", export=True)["items"]
        self.client.export_vcards.assert_called_once_with([{"ID": "two"}])
        self.assertEqual(rows, [{"contact_id": handles[1], "content": "phone-only"}])
        self.client.api.get.return_value = {"Contacts": [], "Total": 2}
        with self.assertRaises(ToolError):
            self.call("list_contact_records")
        with self.assertRaises(ToolError):
            self.call("list_contact_records", page=-1)

    def test_native_contact_and_calendar(self):
        self.expanded()
        token = self.call("list_contacts")["items"][0]["contact_id"]
        self.client.review_contact.return_value = Row(
            id="private-id",
            name="Ana",
            emails=[],
            phones=[],
            org="",
            title="",
            note="ok",
        )
        self.client.review_contact.return_value = (
            self.client.review_contact.return_value,
            "snapshot",
        )
        self.assertEqual(self.call("get_contact", contact_id=token)["note"], "ok")
        self.call("create_contact", name="Lee", email="lee@example.org")
        self.client.create_contact.assert_called_once_with(
            name="Lee", emails=["lee@example.org"]
        )
        self.client.create_event.return_value = {"id": "event"}
        self.call(
            "create_event",
            title="Review",
            start="20260101T000000Z",
            end="20260101T010000Z",
        )
        self.assertEqual(self.client.create_event.call_args.args, ("selected",))
        self.assertNotIn("attendees", self.client.create_event.call_args.kwargs)
        self.call("create_event", title="Call", start="20261123T180000", end="20261123T190000",
                  timezone="Australia/Sydney", rrule="FREQ=WEEKLY;BYDAY=MO")
        args = self.client.create_event.call_args.kwargs
        self.assertEqual(args["start"].tzinfo.key, "Australia/Sydney")
        self.assertEqual(args["rrule"], "FREQ=WEEKLY;BYDAY=MO")

    def test_account_alias(self):
        self.expanded()
        self.client.api.get.return_value = {"Addresses": [
            {"Status": 1, "Email": "Alias@example.org", "Send": 0},
            {"Status": 0, "Email": "disabled@example.org"},
        ]}
        for name in ("alias", "disabled", "unrelated"):
            result = self.call("check_contact_account", address=name + "@example.org")
            self.assertIs(result["matches"], name == "alias")
        self.assertEqual(self.cfg["senders"], ["owner@example.org"])

    def test_reviewed_files_and_senders(self):
        self.expanded()
        drive = self.client.drive.return_value
        drive.list_folder.return_value[0]["revision_id"] = "rev"
        drive.download.return_value = ("Test", "text/plain", b"text")
        digest = self.call("download_file", path="Test")["sha256"]
        drive.download.assert_called_once_with(
            "Approved/Test", expected_revision="rev", size_limit=service.provider.MAX_BYTES
        )
        for path in ("Test", "../test", "dir/../test", "/foo", "bad\\path"):
            with self.assertRaises(ToolError):
                self.call("upload_file", path=path, content="x")
        drive.upload.assert_not_called()
        self.call("upload_file", path="new", content="x")
        drive.upload.assert_called_once_with("Approved", "new", b"x", "text/plain")
        kwargs = dict(
            sender="owner@example.org",
            recipients=["to@example.org"],
            subject="Reviewed",
            body="Hi",
            files={"Test": digest},
        )
        for change in (
            {"sender": "other@example.org"},
            {"recipients": ["a@example.org\nBcc:b@example.org"]},
            {"files": {"Test": "wrong"}},
        ):
            with self.assertRaises(ToolError):
                self.call("send_email", **dict(kwargs, **change))
        self.call("save_draft", **kwargs)
        self.client.send.assert_not_called()
        self.assertEqual(
            self.client.save_draft.call_args.kwargs["attachments"][0]["data"], b"text"
        )
        self.call("send_email", **kwargs)
        self.client.send.assert_called_once()
        self.policy["grants"] = ["draft"]
        with self.assertRaises(ValueError):
            lite.call(self.cfg, "send_email", **kwargs)
        with self.assertRaises(ValueError):
            lite.call(self.cfg, "save_draft", **kwargs)
        self.client.send.assert_called_once()
        self.client.save_draft.assert_called_once()

    def test_reviewed_updates_and_delete(self):
        self.expanded()
        token = self.call("list_contacts")["items"][0]["contact_id"]
        self.client.review_contact.return_value = (Row(id="private-id"), "v2")
        with self.assertRaises(ToolError):
            self.call("delete_contact", contact_id=token, snapshot="v1")
        self.client.remove_contact.assert_not_called()
        self.call("update_contact", contact_id=token, snapshot="v2", note="Reviewed")
        self.client.update_contact.assert_called_once_with(
            "private-id", expected_snapshot="v2", note="Reviewed"
        )
        self.client.remove_contact.return_value = True
        self.call("delete_contact", contact_id=token, snapshot="v2")
        self.client.remove_contact.assert_called_once_with(
            "private-id", expected_snapshot="v2"
        )

        event = self.client.list_events.return_value[0]
        event.id = "event"
        event.rrule = "FREQ=WEEKLY"
        event.exdates = ()
        event.recurrence_id = None
        event.num_attendees = 0
        event.description = "private"
        event.location = "Test"
        self.client.review_event.return_value = (event, "rev")
        handle = self.call(
            "list_events", start="20260101T000000Z", end="20260103T000000Z"
        )["items"][0]["event_id"]
        snapshot = self.call("get_event", event_id=handle)["snapshot"]
        args = dict(event_id=handle, snapshot=snapshot)
        with self.assertRaises(ToolError):
            self.call("delete_event", **args)
        self.client.delete_event.assert_not_called()
        self.call("update_event", **args, title="Edited")
        self.client.update_event.assert_called_once_with(
            "selected", "event", summary="Edited", expected_snapshot="rev"
        )
        event.rrule = ""
        self.call("delete_event", **args)
        self.client.delete_event.assert_called_once_with(
            "selected", "event", expected_snapshot="rev"
        )

        drive = self.client.drive.return_value
        item = drive.list_folder.return_value[0]
        item.update(link_id="link", revision_id="r1")
        file_id = self.call("list_files")["items"][0]["file_id"]
        self.call("rename_file", path="Test", file_id=file_id, new_name="next")
        drive.rename.assert_called_once_with(
            "Approved/Test", "next", expected_link="link", expected_revision="r1"
        )
        item["revision_id"] = "r2"
        with self.assertRaises(ToolError):
            self.call("trash_file", path="Test", file_id=file_id)
        drive.trash.assert_not_called()
        current = self.call("list_files")["items"][0]["file_id"]
        self.call("trash_file", path="Test", file_id=current)
        drive.trash.assert_called_once_with(
            "Approved/Test", expected_link="link", expected_revision="r2"
        )

    def test_standalone_read_write_discovery(self):
        self.expanded()
        path = self.root / "config.json"
        aliases = dict(write=True, forwarding=True, delete=True, token="a" * 64)
        owner.activate_lite(path, self.cfg, [], aliases=aliases)
        self.host = vm.configured_server(json.loads(path.read_text()))
        tools = {tool.name: tool for tool in asyncio.run(self.host.list_tools())}
        import simplelogin

        self.assertTrue(simplelogin.TOOLS.keys() <= tools.keys())
        self.assertFalse(tools["send_email"].annotations.readOnlyHint)
        self.assertTrue(tools["get_event"].annotations.readOnlyHint)
        caps = self.call("capabilities")
        self.assertFalse(caps["read_only"])
        self.assertTrue(all(p["delete"] for p in caps["service_permissions"].values()))
        owner.reset_lite(path, self.cfg["uid"])
        self.assertFalse(path.exists())

    def test_filter_tools_require_explicit_grant_in_both_processes(self):
        names = {"list_filters", "save_filter", "delete_filter"}
        self.expanded()
        self.cfg["grants"] = [g for g in self.cfg["grants"] if g != "filters"]
        old = vm.configured_server({"backend": "protonlite", "protonlite": self.cfg})
        self.assertFalse(
            names.intersection(t.name for t in asyncio.run(old.list_tools()))
        )
        tools = {t.name: t for t in asyncio.run(self.host.list_tools())}
        self.assertTrue(tools["list_filters"].annotations.readOnlyHint)
        self.assertFalse(tools["save_filter"].annotations.readOnlyHint)
        self.assertTrue(names.issubset(self.call("capabilities")["operations"]))
        self.policy["grants"].remove("filters")
        for name in names:
            with self.assertRaises(PermissionError):
                self.reader.dispatch(name, {})
        with self.assertRaises(ToolError):
            self.call("list_filters")
        self.client.api.get.assert_not_called()

    def filter_fixture(self):
        self.expanded()
        self.policy["user_id"] = "fixture-owner"
        labels = [
            {"ID": "folder-1", "Type": 3, "Name": "GitHub"},
            {"ID": "label-1", "Type": 1, "Name": "Review"},
        ]
        self.client.list_labels.return_value = labels
        api = self.client.api
        rows = [
            dict(
                ID="private-filter",
                Name="Earlier",
                Priority=2,
                Status=0,
                Sieve='require "fileinto";',
                Version=2,
            ),
            dict(
                ID="standard",
                Name="Primary",
                Priority=1,
                Status=1,
                Simple={"Conditions": ["sales"]},
                Version=2,
            ),
        ]
        api.get.return_value = {"Filters": rows}
        api.put.return_value = {"Issues": []}
        args = dict(
            name="GitHub",
            field="domain",
            value="*@github.com",
            destination="Folders/GitHub",
        )
        return api, rows, labels, args

    def test_filter_lifecycle_through_mcp_and_owner_socket(self):
        api, rows, _, args = self.filter_fixture()
        page = self.call("list_filters", limit=1)
        first = page["filters"][0]
        self.assertTrue(page["more"])
        self.assertEqual(first["simple"], rows[1]["Simple"])
        second = self.call("list_filters", offset=1)["filters"][0]
        self.assertFalse(second["enabled"])
        self.assertEqual(second["sieve"], rows[0]["Sieve"])
        self.assertNotIn("private-filter", str(second))
        preview = self.call("save_filter", **args)
        self.assertTrue(preview["requires_confirmation"])
        script = preview["after"]["sieve"]
        self.assertIn('address :domain :is "From" "github.com"', script)
        self.assertIn('fileinto "GitHub";', script)
        self.assertIn("spamtest", script)
        api.post.assert_not_called()
        api.put.assert_not_called()
        created = dict(Name="GitHub", Sieve=script, Version=2, Status=1)
        api.post.return_value = {"Filter": dict(created, Priority=3, ID="created")}
        confirm = preview["confirmation"]
        self.assertTrue(self.call("save_filter", **args, confirmation=confirm)["saved"])
        api.put.assert_called_once_with(
            "/mail/v4/filters/check", json_body=dict(Version=2, Sieve=script)
        )
        api.post.assert_called_once_with(
            "/mail/v4/filters", json_body=dict(created, ID="")
        )
        with self.assertRaises(ToolError):
            self.call("save_filter", **args, confirmation=confirm)
        api.post.assert_called_once()
        args.update(
            filter_id=second["filter_id"],
            field="recipient",
            value="bot@example.org",
            destination="Labels/Review",
            enabled=False,
        )
        review = self.call("save_filter", **args)
        self.assertEqual(review["before"], second)
        self.assertEqual(review["action"], "replace")
        updated = review["after"]["sieve"]
        self.assertIn('["To", "Cc", "Bcc"] "bot@example.org"', updated)
        self.assertIn('fileinto "Review";', updated)
        body = dict(Name="GitHub", Status=0, Version=2, Sieve=updated)
        api.put.side_effect = [{"Issues": []}, {"Filter": dict(rows[0], **body)}]
        self.call("save_filter", **args, confirmation=review["confirmation"])
        api.put.assert_called_with("/mail/v4/filters/private-filter", json_body=body)
        rows[0].update(body)
        delete = dict(filter_id=second["filter_id"])
        preview = self.call("delete_filter", **delete)
        self.assertEqual(preview["before"]["sieve"], updated)
        api.delete.assert_not_called()
        delete["confirmation"] = preview["confirmation"]
        self.assertTrue(self.call("delete_filter", **delete)["deleted"])
        with self.assertRaises(ToolError):
            self.call("delete_filter", **delete)
        api.delete.assert_called_once_with("/mail/v4/filters/private-filter")

    def test_filters_fail_closed_on_changed_review_target_or_expiry(self):
        api, rows, labels, args = self.filter_fixture()

        def preview():
            return self.call("save_filter", **args)["confirmation"]

        token = preview()
        labels[0]["ID"] = "replaced-folder"
        with self.assertRaises(ToolError):
            self.call("save_filter", **args, confirmation=token)
        token = preview()
        with self.assertRaises(ToolError):
            self.call(
                "save_filter", **dict(args, value="example.org"), confirmation=token
            )
        token = preview()
        rows[1]["Priority"] = 9
        with self.assertRaises(ToolError):
            self.call("save_filter", **args, confirmation=token)
        token = preview()
        with patch.dict(self.policy, user_id="different"), self.assertRaises(ToolError):
            self.call("save_filter", **args, confirmation=token)
        token = preview()
        old = self.reader.operations.previews["mail-filter"]
        self.reader.operations.previews["mail-filter"] = (0, *old[1:])
        with self.assertRaises(ToolError):
            self.call("save_filter", **args, confirmation=token)
        handle = self.call("list_filters")["filters"][0]["filter_id"]
        token = self.call("delete_filter", filter_id=handle)["confirmation"]
        rows[0]["Sieve"] = "changed"
        with self.assertRaises(ToolError):
            self.call("delete_filter", filter_id=handle, confirmation=token)
        api.put.assert_not_called()
        api.delete.assert_not_called()
        api.post.assert_not_called()

    def test_filter_inventory_and_confirmation_fail_closed(self):
        api, rows, _, args = self.filter_fixture()
        first = self.call("save_filter", **args)["confirmation"]
        self.call("save_filter", **dict(args, name="Second preview"))
        with self.assertRaises(ToolError):
            self.call("save_filter", **args, confirmation=first)
        for broken in (
            None,
            [rows[0], rows[0]],
            [dict(rows[0], ID="order")],
            [dict(rows[0], Status=42)],
            [dict(rows[0], Priority="unexpected")],
        ):
            api.get.return_value = {"Filters": broken}
            with self.subTest(rows=broken), self.assertRaises(ToolError):
                self.call("save_filter", **args)
        api.put.assert_not_called()
        api.post.assert_not_called()
        api.delete.assert_not_called()

    def test_filters_validation_and_escaping(self):
        api, _, labels, args = self.filter_fixture()
        for invalid in (
            dict(destination="Trash"),
            dict(destination="Folders/Missing"),
            dict(destination="Labels/GitHub"),
            dict(destination="Folders/a/b"),
            dict(field="script"),
            dict(field="sender", value="*@example.org"),
            dict(value="example.org*"),
            dict(value="foo\r\nbar"),
            dict(field="subject", value="${1}"),
            dict(name="earlier"),
            dict(filter_id="private-filter"),
            dict(field="subject", value=""),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ToolError):
                self.call("save_filter", **dict(args, **invalid))
        labels.append({"ID": "conflict", "Name": "github", "Type": 1})
        with self.assertRaises(ToolError):
            self.call("save_filter", **args)
        labels.pop()
        args.update(field="subject", value='a"b\\c')
        script = self.call("save_filter", **args)["after"]["sieve"]
        self.assertIn('header :contains "Subject" "a\\"b\\\\c"', script)
        args.update(field="sender", value="notifications@example.org")
        preview = self.call("save_filter", **args)
        self.assertIn(
            'address :is "From" "notifications@example.org"', preview["after"]["sieve"]
        )
        api.put.return_value = {"Issues": [{"error": "bad rule"}]}
        with self.assertRaises(ToolError):
            self.call("save_filter", **args, confirmation=preview["confirmation"])
        api.post.assert_not_called()
        api.put.return_value = {"Issues": []}
        api.post.side_effect = TimeoutError()
        token = self.call("save_filter", **args)["confirmation"]
        for _ in range(2):
            with self.assertRaises(ToolError):
                self.call("save_filter", **args, confirmation=token)
        api.post.assert_called_once()

    def test_filter_transport_is_separate_from_folder_grant(self):
        base = "https://mail.proton.me/api/mail/v4/filters"
        for grants in (["folders", "send"], ["filters"]):
            http = Mock()
            http.request.return_value.status_code = 200
            service.provider.restrict_transport(http, grants)
            for verb, suffix in (
                ("GET", ""),
                ("POST", ""),
                ("PUT", "/check"),
                ("PUT", "/order"),
                ("PUT", "/id/enable"),
                ("PUT", "/id/disable"),
                ("PUT", "/id"),
                ("DELETE", "/id"),
            ):
                if "filters" in grants:
                    http.request(verb, base + suffix)
                else:
                    with self.assertRaises(PermissionError):
                        http.request(verb, base + suffix)
            for verb, suffix in (
                ("POST", "/apply"),
                ("DELETE", "/check"),
                ("PUT", "/../messages"),
                ("DELETE", ""),
            ):
                with self.assertRaises(PermissionError):
                    http.request(verb, base + suffix)

    def workflow_header(self, key="id1", sender="a@github.com", labels=("0",)):
        row = message(sender, labels)
        row.id = key
        row.to = [Row(address="owner@example.org"), Row(address="team@example.org")]
        row.cc = [Row(address="other@example.org"), Row(address="team@example.org")]
        row.bcc = [Row(address="private@example.org")]
        row.conversation_id = "conv"
        row.num_attachments = 1
        row.headers = {"Reply-To": "Help <help@example.org>"}
        return row

    def test_workflow_backfill_scopes_and_rechecks_every_match(self):
        api, rows, _, args = self.filter_fixture()
        rows[1]["Sieve"] = "stop;"
        visible = self.workflow_header()
        self.client.list_messages.return_value = [
            visible,
            self.workflow_header("id2", "blocked@example.org"),
            self.workflow_header("id3", "user@sub.github.com"),
        ]
        del args["name"]
        result = self.call("preview_filter_matches", **args)
        self.assertEqual(result["count_on_page"], 1)
        self.assertTrue(result["enabled_rules_in_order"][0]["may_stop"])
        self.assertNotIn("private@example.org", str(result))
        token = self.call("backfill_filter", **args)["confirmation"]
        self.client.apply_label.assert_not_called()
        visible.subject = "changed"
        with self.assertRaises(ToolError):
            self.call("backfill_filter", **args, confirmation=token)
        self.client.apply_label.return_value = 1
        token = self.call("backfill_filter", **args)["confirmation"]
        self.assertTrue(
            self.call("backfill_filter", **args, confirmation=token)["complete"]
        )
        self.client.apply_label.assert_called_once_with("folder-1", ["id1"])
        with self.assertRaises(ToolError):
            self.call("backfill_filter", **args, confirmation=token)
        self.policy["grants"].remove("organize")
        with self.assertRaises(ToolError):
            self.call("backfill_filter", **args)

    def test_workflow_manage_preserves_scripts_and_checks_order(self):
        api, rows, _, _ = self.filter_fixture()
        first, second = [r["filter_id"] for r in self.call("list_filters")["filters"]]
        for action, handle, path in (
            ("pause", first, "standard/disable"),
            ("resume", second, "private-filter/enable"),
        ):
            args = {"action": action, "filter_id": handle}
            review = self.call("manage_filter", **args)
            self.call("manage_filter", **args, confirmation=review["confirmation"])
            api.put.assert_called_with("/mail/v4/filters/" + path)
        with self.assertRaises(ToolError):
            self.call("manage_filter", action="reorder", order=[first, first])
        args = {"action": "reorder", "order": [second, first]}
        token = self.call("manage_filter", **args)["confirmation"]
        rows[0]["Sieve"] = "modified"
        with self.assertRaises(ToolError):
            self.call("manage_filter", **args, confirmation=token)
        token = self.call("manage_filter", **args)["confirmation"]
        self.call("manage_filter", **args, confirmation=token)
        api.put.assert_called_with(
            "/mail/v4/filters/order",
            json_body={"FilterIDs": ["private-filter", "standard"]},
        )

    def test_workflow_search_and_thread_scope(self):
        self.expanded()
        incoming = self.workflow_header()
        outgoing = self.workflow_header("id2", "owner@example.org", ("7",))
        outgoing.time = 90
        self.client.list_messages.return_value = [
            incoming,
            outgoing,
            self.workflow_header("id3", "blocked@example.org"),
        ]
        result = self.call(
            "search_mail_headers",
            sender="a@github.com",
            recipient="team@example.org",
            attachments="with",
        )
        self.assertEqual(len(result["messages"]), 1)
        self.assertTrue(self.client.list_messages.call_args.kwargs["has_attachments"])
        self.assertEqual(
            self.call("search_mail_headers", recipient="te@example.org")["messages"], []
        )
        self.assertEqual(
            self.call("search_mail_headers", attachments="without")["messages"], []
        )
        thread = result["messages"][0]["conversation_id"]
        self.assertNotEqual(thread, "conv")
        combined = self.call("read_mail_thread", conversation_id=thread)
        self.assertEqual([m["folder"] for m in combined["messages"]], ["Sent", "INBOX"])
        with self.assertRaises(ToolError):
            self.call("read_mail_thread", conversation_id="conv")
        self.policy["folders"] = ["INBOX"]
        with self.assertRaises(ToolError):
            self.call("read_mail_thread", conversation_id=thread)

    def test_workflow_reply_all_and_delivery(self):
        self.expanded()
        self.policy["user_id"] = "owner"
        row = self.workflow_header()
        self.client.read_message.return_value = row
        self.client.addresses.return_value = [{"Email": "owner@example.org"}]
        args = {
            "sender": "owner@example.org",
            "body": "Thanks",
            "message_id": self.reader.handle("INBOX", row.id),
        }
        review = self.call("reply_all", **args)
        self.assertEqual(review["to"], ["help@example.org", "team@example.org"])
        self.assertEqual(review["cc"], ["other@example.org"])
        self.assertNotIn("private@example.org", str(review))
        row.cc.append(Row(address="new@example.org"))
        with self.assertRaises(ToolError):
            self.call("reply_all", **args, confirmation=review["confirmation"])
        self.client.send.assert_not_called()
        token = self.call("reply_all", **args)["confirmation"]
        self.call("reply_all", **args, confirmation=token)
        self.assertTrue(self.client.send.call_args.kwargs["reply_all"])
        self.assertEqual(self.client.send.call_args.kwargs["parent_id"], row.id)
        with self.assertRaises(ToolError):
            self.call("reply_all", **args, confirmation=token)
        self.client.send.assert_called_once()

    def test_workflow_scheduling_refuses_ambiguous_or_unauthorized_time(self):
        self.expanded()
        self.policy["user_id"] = "owner"
        args = dict(
            sender="owner@example.org",
            recipients=["guest@example.org"],
            subject="Update",
            body="Hello",
            timezone="Asia/Dubai",
        )
        for stamp in (
            "2039-07-02T09:00:00",
            "2039-07-02T09:00:00+03:00",
            "2000-07-02T09:00:00+04:00",
        ):
            with self.assertRaises(ToolError):
                self.call("schedule_email", **args, send_at=stamp)
        args["send_at"] = "2039-07-02T09:00:00+04:00"
        review = self.call("schedule_email", **args)
        self.client.send.assert_not_called()
        self.call("schedule_email", **args, confirmation=review["confirmation"])
        self.assertEqual(
            self.client.send.call_args.kwargs["delivery_time"], review["delivery_time"]
        )
        self.policy["grants"].remove("schedule")
        with self.assertRaises(ToolError):
            self.call("schedule_email", **args)

    def sharing_fixture(self):
        self.expanded()
        self.policy["user_id"] = "owner"
        me = dict(
            ID="me",
            AddressID="mine",
            Email="owner@example.org",
            Name="Home",
            Color="#123456",
            Permissions=127,
        )
        guest = dict(ID="member", Email="guest@example.org", Permissions=96)
        cal = dict(ID="selected", Owner={"Email": me["Email"]}, Members=[me])
        self.client.addresses.return_value = [{"ID": "mine", "Email": me["Email"]}]
        self.client.list_calendars.return_value = [cal]
        data = {
            "/calendar/v1/user-settings": {
                "CalendarUserSettings": {"DefaultCalendarID": "other"}
            },
            "/calendar/v1/selected/members/all": {"Members": [me, guest]},
            "/calendar/v1/selected/invitations": {"Invitations": []},
        }
        self.client.api.get.side_effect = data.__getitem__
        return cal, guest, data

    def test_workflow_sharing_checks_both_sides_and_permissions(self):
        cal, guest, data = self.sharing_fixture()
        access = self.call("calendar_access")
        self.assertFalse(access["proton_default"])
        self.assertTrue(access["connector_default"])
        self.assertFalse(access["members"][1]["can_edit"])
        args = dict(
            calendar="default", recipient=guest["Email"], action="change", access="edit"
        )
        token = self.call("manage_calendar_share", **args)["confirmation"]
        guest["ID"] = "different"
        with self.assertRaises(ToolError):
            self.call("manage_calendar_share", **args, confirmation=token)
        self.client.api.put.assert_not_called()
        token = self.call("manage_calendar_share", **args)["confirmation"]
        self.call("manage_calendar_share", **args, confirmation=token)
        self.client.api.put.assert_called_once_with(
            "/calendar/v1/selected/members/different/permission",
            json_body={"Permissions": 112},
        )
        cal["Owner"]["Email"] = guest["Email"]
        cal["Members"][0]["Permissions"] = 112
        access = self.call("calendar_access")
        self.assertTrue(access["self"]["can_edit"])
        self.assertIsNone(access["members"])
        with self.assertRaises(ToolError):
            self.call("manage_calendar_share", **args)
        with self.assertRaises(ToolError):
            self.call("set_calendar_preference", action="default")

    def test_workflow_preferences_and_revocation(self):
        _, guest, _ = self.sharing_fixture()
        for action, value, expected in [
            ("colour", "2233aa", {"Color": "#2233AA"}),
            ("name", "Family", {"Name": "Family"}),
            ("default", "", {"DefaultCalendarID": "selected"}),
        ]:
            args = dict(action=action, value=value)
            token = self.call("set_calendar_preference", **args)["confirmation"]
            self.call("set_calendar_preference", **args, confirmation=token)
            self.assertEqual(
                self.client.api.put.call_args.kwargs["json_body"], expected
            )
        args = dict(calendar="default", recipient=guest["Email"], action="revoke")
        token = self.call("manage_calendar_share", **args)["confirmation"]
        self.client.api.delete.assert_not_called()
        self.call("manage_calendar_share", **args, confirmation=token)
        self.client.api.delete.assert_called_once_with(
            "/calendar/v1/selected/members/member"
        )
        self.policy["grants"].remove("calendar_admin")
        with self.assertRaises(ToolError):
            self.call("calendar_access")

    def test_workflow_transport_is_gated(self):
        for grants in (
            ["send", "event_edit"],
            ["send", "calendar_admin", "event_edit", "schedule"],
        ):
            http = Mock()
            http.request.return_value.status_code = 200
            service.provider.restrict_transport(http, grants)
            base = "https://mail.proton.me/api/"
            for method, path, data in [
                ("PUT", "calendar/v1/user-settings", {}),
                ("POST", "calendar/v1/selected/members", {}),
                ("POST", "mail/v4/messages/draft", {"DeliveryTime": 500}),
            ]:
                if "schedule" in grants:
                    http.request(method, base + path, json=data)
                else:
                    with self.assertRaises(PermissionError):
                        http.request(method, base + path, json=data)
            with self.assertRaises(PermissionError):
                http.request("DELETE", base + "calendar/v1/selected")

    def test_native_transport(self):
        http = Mock()
        http.request.return_value.status_code = 200
        service.provider.restrict_transport(http, ["draft", "organize"])
        base = "https://mail.proton.me/api/"
        http.request("POST", base + "mail/v4/messages")
        http.request("PUT", base + "mail/v4/messages/label")
        for method, path in (
            ("POST", "mail/v4/messages/id"),
            ("PUT", "mail/v4/messages/delete"),
            ("DELETE", "mail/v4/messages"),
            ("POST", "contacts/v4/contacts"),
        ):
            with self.assertRaises(PermissionError):
                http.request(method, base + path)

    def test_registry_is_separate(self):
        tools = asyncio.run(self.host.list_tools())
        self.assertEqual(
            {t.name for t in tools},
            {
                "list_unread_emails",
                "search_emails",
                "capabilities",
                "list_contacts",
                "search_contacts",
                "list_files",
                "list_events",
            },
        )
        self.assertTrue(all(t.annotations.readOnlyHint for t in tools))
        caps = self.call("capabilities")
        self.assertTrue(caps["read_only"])
        self.assertNotIn(self.cfg["token"], str(caps))
        self.assertEqual(self.client.mock_calls, [])

    def test_metadata_only(self):
        self.client.list_messages.return_value += [
            message("blocked@example.org"),
            message("test@BLOCKED.invalid"),
            message("outside@example.org", ["3"]),
            message("seen@example.org", unread=False),
        ]
        rows = self.call("list_unread_emails")["messages"]
        self.assertEqual([r["From"] for r in rows], ["allowed@example.org"])
        self.assertNotIn("PRIVATE BODY", str(rows))
        self.assertNotIn("private-id", str(rows))
        self.assertEqual(self.call("search_emails", query="no match")["messages"], [])
        self.assertNotIn("private-id", str(self.call("search_contacts", query="Ana")))
        self.assertNotIn("private-id", str(self.call("list_files")))
        self.client.drive.return_value.list_folder.assert_called_once_with("Approved")
        events = self.call(
            "list_events", start="20260101T000000Z", end="20260103T000000Z"
        )
        self.assertNotIn("private", str(events))
        self.assertEqual(self.client.list_events.call_args.args, ("selected",))

    def test_scope_at_server(self):
        for op, args in [
            ("send", {}),
            ("delete_permanently", {}),
            ("download", {}),
            ("__class__", {}),
            ("mail", {"folder": "Trash", "unread": True, "limit": 1}),
            ("mail", {"folder": "INBOX", "unread": True, "limit": 51}),
            ("contacts", {"limit": 1, "offset": -1}),
            ("drive", {"limit": 1, "folder": "../outside"}),
            (
                "calendar",
                {"limit": 1, "start": "20260101T000000Z", "end": "20260301T000000Z"},
            ),
            ("calendar", {"limit": 1, "calendar_id": "other"}),
        ]:
            with self.subTest(op=op), self.assertRaises(ValueError):
                lite.call(self.cfg, op, **args)
        self.policy["services"] = []
        with self.assertRaises(ValueError):
            lite.call(self.cfg, "probe", service="drive")
        with self.assertRaises(ToolError):
            self.call("list_contacts")
        self.assertEqual(self.client.mock_calls, [])

    def test_denied_token_or_wrong_peer(self):
        with self.assertRaises(ValueError):
            lite.call(dict(self.cfg, token="b" * 64), "drive", limit=1)
        with self.assertRaises(PermissionError):
            lite.call(dict(self.cfg, uid=self.cfg["uid"] + 1), "drive", limit=1)
        self.assertEqual(self.client.mock_calls, [])

    def test_failure_is_sanitized_and_stops(self):
        self.client.list_contact_emails.side_effect = RuntimeError("private-secret")
        status = self.call("capabilities", check_services=True)["status"]
        self.assertEqual(
            status,
            {
                "contacts": "unavailable",
                "calendar": "connected",
                "drive": "connected",
                "simplelogin": "disabled",
            },
        )
        with self.assertRaises(ToolError) as error:
            self.call("list_contacts")
        self.assertNotIn("private-secret", str(error.exception))
        with (
            patch.object(lite, "SOCKET", self.root / "absent"),
        ):
            with self.assertRaises(ToolError):
                self.call("list_unread_emails")

    def test_cutover_and_reset_never_reactivate_old_credentials(self):
        from deploy.cutover import retire
        path = self.root / "config.json"
        old = {"folders": ["INBOX"], "sha256": "0"*64, "password": "old", "blocked_senders": ["@deny"]}
        path.write_text(json.dumps(old))
        with self.assertRaises(vm.Refused):
            vm.configured_server(old)
        retire(path)
        backup = self.root / "retired-config.json"
        self.assertEqual(json.loads(backup.read_text()), old)
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(ValueError):
            owner.activate_lite(path, self.cfg, [])
        owner.activate_lite(path, self.cfg, ["@deny"])
        retire(path)
        self.assertEqual(json.loads(path.read_text()), {"backend":"protonlite", "protonlite":self.cfg})
        with self.assertRaises(SystemExit):
            owner.reset_lite(path, self.cfg["uid"]+1)
        owner.reset_lite(path, self.cfg["uid"])
        self.assertFalse(path.exists())
        self.assertEqual(owner.previous_policy(path), ["@deny"])

    def test_fresh_install_without_optional_services(self):
        path = self.root / "config.json"
        owner.activate_lite(path, dict(self.cfg, services=[]), [])
        with patch.dict(os.environ, CREDENTIALS_DIRECTORY=str(self.root)):
            host = vm.configured_server(vm.settings())
        self.assertEqual(
            {t.name for t in asyncio.run(host.list_tools())},
            {"capabilities", "list_unread_emails", "search_emails"},
        )
        owner.reset_lite(path, self.cfg["uid"])
        self.assertFalse(path.exists())

    def test_no_existing_inbox_permission(self):
        path = self.root / "config.json"
        from deploy.cutover import retire
        path.write_text('{"folders":["Archive"],"sha256":"test"}')
        with self.assertRaises(SystemExit):
            retire(path)

    def test_network_policy(self):
        http = Mock()
        original = http.request
        original.return_value.status_code = 200
        service.provider.restrict_transport(http)
        base = "https://mail.proton.me/api/"
        for method, url in [
            ("DELETE", base + "mail"),
            ("POST", base + "send"),
            ("GET", "https://example.org/"),
            ("PUT", base + "contacts"),
        ]:
            with self.assertRaises(PermissionError):
                http.request(method, url)
        original.assert_not_called()
        http.request("POST", base + "auth/v4/refresh")
        self.assertFalse(original.call_args.kwargs["allow_redirects"])
        self.assertFalse(http.trust_env)
        original.return_value.status_code = 302
        with self.assertRaises(PermissionError):
            http.request("GET", base + "mail")


@unittest.skipUnless(
    os.environ.get("VULTIMAIL_TEST_LITE_PYTHON"), "Separate SDK environment required"
)
class SDKIntegration(unittest.TestCase):
    def test_private_process_through_stdio(self):
        import subprocess
        import shutil
        import sys
        import time

        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            path = Path(tmp)
            env = {
                "HOME": tmp,
                "PATH": os.environ["PATH"],
                "GNUPGHOME": str(path / "gnupg"),
            }
            if shutil.which("gpg"):
                (path / "gnupg").mkdir(mode=0o700)
                subprocess.run(
                    [
                        "gpg",
                        "--batch",
                        "--passphrase",
                        "",
                        "--quick-generate-key",
                        "Test <test@example.invalid>",
                        "rsa2048",
                        "encrypt",
                        "1d",
                    ],
                    env=env,
                    check=True,
                    capture_output=True,
                )
                keys = subprocess.check_output(
                    ["gpg", "--with-colons", "--list-keys"], env=env, text=True
                )
                fpr = next(
                    line.split(":")[9]
                    for line in keys.splitlines()
                    if line.startswith("fpr:")
                )
                owner.save(path / "protonlite-recipient", fpr)
            local = {
                "uid": os.getuid(),
                "token": "d" * 64,
                "services": ["contacts"],
                "grants": ["organize", "empty_trash", "contact_details", "filters"],
                "folders": ["INBOX", "Trash"],
            }
            owner.save(
                path / "protonlite.json",
                json.dumps(dict(local, user_id="stable-owner", blocked_senders=[])),
            )
            worker = path / "worker"
            worker.mkdir()
            owner.save(
                worker / "config.json",
                json.dumps({"backend": "protonlite", "protonlite": local}),
            )
            process = subprocess.Popen(
                [
                    os.environ["VULTIMAIL_TEST_LITE_PYTHON"],
                    "-I",
                    "-B",
                    str(root / "tests/lite_sdk_fixture.py"),
                ],
                cwd=tmp,
                env=env,
            )
            try:
                for _ in range(100):
                    if (path / "adapter.sock").exists() or process.poll() is not None:
                        break
                    time.sleep(0.05)
                self.assertIsNone(process.poll())
                script = (
                    "import sys,runpy;from pathlib import Path;sys.path.insert(0,sys.argv[1]);"
                    "import lite;lite.SOCKET=Path(sys.argv[2]);"
                    "runpy.run_module('vultimail',run_name='__main__')"
                )

                async def smoke():
                    params = StdioServerParameters(
                        command=sys.executable,
                        args=[
                            "-I",
                            "-B",
                            "-c",
                            script,
                            str(root),
                            str(path / "adapter.sock"),
                        ],
                        env={"CREDENTIALS_DIRECTORY": str(worker)},
                    )
                    async with (
                        stdio_client(params) as streams,
                        ClientSession(*streams) as client,
                    ):
                        await client.initialize()
                        tools = (await client.list_tools()).tools
                        self.assertEqual(
                            {t.name for t in tools},
                            {
                                "capabilities",
                                "search_emails",
                                "list_unread_emails",
                                "organize_email",
                                "delete_email",
                                "empty_trash",
                                "list_filters",
                                "manage_filter",
                                "save_filter",
                                "delete_filter",
                                "list_contacts",
                                "search_contacts",
                                "list_contact_records",
                                "read_contact",
                                "check_contact_account",
                                "get_contact",
                                "find_duplicate_contacts",
                            },
                        )
                        result = await client.call_tool("list_unread_emails", {})
                        self.assertFalse(result.isError)
                        self.assertEqual(
                            result.structuredContent["messages"][0]["Subject"],
                            "Fixture",
                        )
                        self.assertNotIn("fixture-pass", str(result))
                        self.assertNotIn("new-fixture", str(result))
                        rule = dict(
                            name="GitHub",
                            field="domain",
                            value="github.com",
                            destination="Folders/GitHub",
                        )
                        preview = await client.call_tool("save_filter", rule)
                        self.assertFalse(preview.isError)
                        saved = await client.call_tool(
                            "save_filter",
                            dict(
                                rule,
                                confirmation=preview.structuredContent["confirmation"],
                            ),
                        )
                        self.assertTrue(saved.structuredContent["saved"])
                        listing = await client.call_tool("list_filters", {})
                        self.assertEqual(listing.structuredContent["total"], 1)
                        self.assertNotIn("private-rule", str(listing))
                        key = listing.structuredContent["filters"][0]["filter_id"]
                        preview = await client.call_tool(
                            "delete_filter", {"filter_id": key}
                        )
                        removed = await client.call_tool(
                            "delete_filter",
                            {
                                "filter_id": key,
                                "confirmation": preview.structuredContent[
                                    "confirmation"
                                ],
                            },
                        )
                        self.assertTrue(removed.structuredContent["deleted"])
                        token = result.structuredContent["messages"][0]["message_id"]
                        moved = await client.call_tool(
                            "delete_email", {"message_id": token, "folder": "INBOX"}
                        )
                        self.assertFalse(moved.isError)
                        self.assertTrue(moved.structuredContent["accepted"])
                        preview = await client.call_tool("empty_trash", {})
                        self.assertEqual(preview.structuredContent["eligible"], 1)
                        deleted = await client.call_tool(
                            "empty_trash",
                            {"confirmation": preview.structuredContent["preview"]},
                        )
                        self.assertEqual(deleted.structuredContent["removed"], 1)
                        self.assertEqual(deleted.structuredContent["remaining"], 0)
                        index = await client.call_tool("list_contact_records", {})
                        export = await client.call_tool("list_contact_records", {"export": True})
                        self.assertFalse(index.isError or export.isError)
                        record = export.structuredContent["items"][0]
                        self.assertEqual(record["contact_id"], index.structuredContent["items"][0]["contact_id"])
                        self.assertNotIn("private-contact", str(record))
                        self.assertIn("UID:fixture", record["content"])
                        cards = set()
                        for entry in index.structuredContent["items"]:
                            read = await client.call_tool("read_contact", {"path": entry["contact_id"]})
                            self.assertFalse(read.isError)
                            self.assertIn("UID:proton-", read.structuredContent["content"])
                            self.assertNotIn("private-contact", str(read))
                            cards.add(read.structuredContent["content"])
                        self.assertEqual(len(cards), 28)

                asyncio.run(asyncio.wait_for(smoke(), timeout=30))
                if shutil.which("gpg"):
                    encrypted = path / lite.session_name(fpr)
                    self.assertFalse((path / "protonlite-session.json").exists())
                    self.assertNotIn(b"fixture-pass", encrypted.read_bytes())
                    saved = json.loads(
                        subprocess.check_output(
                            ["gpg", "--batch", "--decrypt", str(encrypted)], env=env
                        )
                    )
                else:
                    saved = json.loads((path / "fixture.json").read_text())
                self.assertEqual(saved["refresh_token"], "new-refresh")
                self.assertEqual(list(worker.iterdir()), [worker / "config.json"])
            finally:
                process.terminate()
                process.wait(timeout=5)


class PrivateSetup(unittest.TestCase):
    def test_default_login_and_restart(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(owner, "STATE", Path(tmp)),
            patch.object(owner, "setup_lite") as setup,
        ):
            owner.login()
            setup.assert_called_once_with(read_only=False)
            policy = dict(token="b" * 64, uid=123, services=[], user_id="private")
            owner.save(Path(tmp) / "protonlite.json", json.dumps(policy))
            with (
                patch("builtins.input", return_value=""),
                patch.object(owner, "start"),
                patch.object(owner, "probe_lite") as probe,
            ):
                owner.login()
                self.assertNotIn("user_id", probe.call_args.args[0])
                setup.assert_called_once()

    def test_update_alias_service_only_for_active_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            local = dict(token="a" * 64, write=True, forwarding=True, delete=False)
            cfg = dict(
                backend="protonlite", protonlite=dict(uid=123, grants=["content"])
            )
            owner.save(path, json.dumps(cfg))
            with self.assertRaises(ValueError):
                owner.save_simplelogin(path, local, uid=456)
            owner.save_simplelogin(path, local, uid=123)
            self.assertEqual(json.loads(path.read_text()), dict(cfg, simplelogin=local))

    def test_staged_renewal(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(owner, "STATE", Path(tmp)),
        ):
            root = Path(tmp)
            fpr = "A" * 40
            owner.save(root / "protonlite-recipient", fpr)
            session = root / lite.session_name(fpr)
            owner.save(session, "original")
            policy = {"user_id": "account"}

            def login(*args):
                owner.save(Path(args[-2]), "candidate")

            with (
                patch.object(owner, "run", side_effect=login),
                patch.object(owner, "stop_lite") as stop,
                patch.object(owner, "start"),
                patch.object(owner, "probe_lite") as probe,
                patch("subprocess.check_output") as details,
            ):
                details.return_value = '{"user_id":"other","senders":[]}'
                with self.assertRaises(SystemExit):
                    owner.reconnect(policy, {})
                stop.assert_not_called()
                self.assertEqual(session.read_text(), "original")
                details.return_value = '{"user_id":"account","senders":[]}'
                probe.side_effect = ValueError
                with self.assertRaises(ValueError):
                    owner.reconnect(policy, {})
                self.assertEqual(session.read_text(), "original")
                probe.side_effect = None
                owner.reconnect(policy, {})
                self.assertEqual(session.read_text(), "candidate")

    def test_recipient_creation_and_binding(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(owner, "STATE", Path(tmp)),
            patch("builtins.input", return_value=""),
            patch("subprocess.check_output") as gpg,
        ):
            gpg.return_value = "[GNUPG:] KEY_CREATED P " + "A" * 40 + "\n"
            self.assertEqual(owner.recipient(), "A" * 40)
            self.assertEqual(owner.recipient(), "A" * 40)
            gpg.assert_called_once()
        client = Mock()
        client.api.get.return_value = {"User": {"ID": "owner"}}
        service.provider.check_account(client, {"user_id": "owner"})
        with self.assertRaises(PermissionError):
            service.provider.check_account(client, {"user_id": "wrong"})

    def test_read_write_setup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "lite-venv/bin").mkdir(parents=True)
            (path / "lite-venv/bin/python").touch()
            details = {
                "user_id": "fixture-account",
                "senders": ["owner@example.org"],
                "calendars": [{"id": "id", "name": "Test"}],
            }
            with (
                patch.object(owner, "BASE", path),
                patch.object(owner, "STATE", path),
                patch.object(owner, "stop_lite"),
                patch.object(owner, "start"),
                patch.object(owner, "run") as run,
                patch.object(lite, "call"),
                patch("socket.socket"),
                patch(
                    "builtins.input",
                    side_effect=[
                        "y",
                        "A" * 40,
                        "y",
                        "1",
                        "y",
                        "Test",
                        "",
                        "",
                        "n",
                    ],
                ),
                patch(
                    "subprocess.check_output",
                    side_effect=[json.dumps([]), json.dumps(details)],
                ),
            ):
                owner.setup_lite(read_only=False)
            local, _ = json.loads(run.call_args.kwargs["input"])
            self.assertEqual(set(local["grants"]), set(lite.GRANTS) - set(owner.OPTIONAL_GRANTS))
            self.assertEqual(local["folders"], list(lite.LABELS))
            self.assertEqual(local["senders"], ["owner@example.org"])
            self.assertIn("--activate-lite", run.call_args.args)
            self.assertIn(lite.session_name("A" * 40), str(run.call_args_list))

    def test_setup_local_handoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "lite-venv/bin").mkdir(parents=True)
            (path / "lite-venv/bin/python").touch()
            (path / lite.session_name("A" * 40)).touch()
            details = {
                "user_id": "fixture-account",
                "senders": ["owner@example.org"],
                "calendars": [{"id": "chosen", "name": "Team"}],
            }
            with (
                patch.object(owner, "BASE", path),
                patch.object(owner, "STATE", path),
                patch.object(owner, "stop_lite"),
                patch.object(owner, "start"),
                patch.object(owner, "run") as run,
                patch.object(lite, "call") as call,
                patch("socket.socket"),
                patch(
                    "builtins.input",
                    side_effect=["y", "A" * 40, "", "y", "1", "y", "Bot"],
                ),
                patch(
                    "subprocess.check_output",
                    side_effect=['["@blocked"]', json.dumps(details)],
                ),
            ):
                owner.setup_lite()
            policy = json.loads((path / "protonlite.json").read_text())
            self.assertEqual(policy["calendar_id"], "chosen")
            self.assertEqual(policy["drive_root"], "Bot")
            self.assertEqual(policy["user_id"], "fixture-account")
            self.assertEqual(call.call_count, 4)
            local, blocked = json.loads(run.call_args.kwargs["input"])
            self.assertEqual(blocked, ["@blocked"])
            self.assertEqual(set(local), {"token", "services", "uid"})
            self.assertEqual(local["services"], ["calendar", "contacts", "drive"])
            self.assertNotIn("fixture-account", str(run.call_args_list))

    def test_failed_probe_leaves_config_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "lite-venv/bin").mkdir(parents=True)
            (path / "lite-venv/bin/python").touch()
            with (
                patch.object(owner, "BASE", path),
                patch.object(owner, "STATE", path),
                patch.object(owner, "stop_lite") as stop,
                patch.object(owner, "start"),
                patch.object(owner, "run") as run,
                patch.object(lite, "call", side_effect=ValueError),
                patch("socket.socket"),
                patch("builtins.input", side_effect=["y", "B" * 40, "n", "n", ""]),
                patch(
                    "subprocess.check_output", side_effect=["[]", '{"user_id":"owner"}']
                ),
                self.assertRaises(ValueError),
            ):
                owner.setup_lite()
            self.assertFalse((path / "protonlite.json").exists())
            self.assertNotIn("--activate-lite", str(run.call_args_list))
            self.assertEqual(stop.call_count, 2)

    def test_listener_restarts_after_switch_error(self):
        with patch("subprocess.run") as run:
            run.return_value.returncode = 0
            with self.assertRaises(ValueError):
                owner.switch_config(Mock(side_effect=ValueError))
            self.assertEqual(
                [c.args[0][-1] for c in run.call_args_list], ["stop", "start"]
            )
