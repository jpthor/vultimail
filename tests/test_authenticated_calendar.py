"""Only synthetic calendar records, the mock-linked owner and loopback DAV."""

import json
import os
import subprocess
import unittest
from pathlib import Path

import test_authenticated_dav as dav

EVENT = (
    b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:e1\r\n"
    b"DTSTAMP:20261224T090000Z\r\nDTSTART:20261224T100000Z\r\n"
    b"DTEND:20261224T110000Z\r\nSUMMARY:Private meeting\r\n"
    b"LOCATION:My place\r\nDESCRIPTION:Notes\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
)


@unittest.skipUnless(dav.MOCK and dav.DAV, "requires Blood DAV and mock-linked owner")
class CalendarWrites(unittest.TestCase):
    setUp = dav.AuthenticatedDAV.setUp
    request = dav.AuthenticatedDAV.request
    start_dav = dav.AuthenticatedDAV.start_dav
    start_owner = dav.AuthenticatedDAV.start_owner
    encrypted_records = dav.AuthenticatedDAV.encrypted_records

    def save(self, name, data):
        path = self.root / (name + ".json")
        path.write_text(json.dumps(data))
        path.chmod(0o600)

    def start(self, scope="calendar-delete", write=True, delete=True, mcp=False):
        self.encrypted_records()
        cfg = json.loads((self.root / "policy.json").read_bytes())
        if mcp:
            cfg.update(
                worker_calendar=True,
                worker_event_create=True,
                worker_event_edit=True,
                worker_event_delete=True,
            )
        self.save("policy", dict(cfg, calendar_write=write, calendar_delete=delete))
        self.save("events", {"Code": 1000, "Events": [], "More": 0})
        self.save(
            "event_sync",
            {
                "Code": 1001,
                "Responses": [{"Response": {"Code": 1000, "Event": {"ID": "e1"}}}],
            },
        )
        self.env["VM_EVENT_CAPTURE"] = "1"
        self.capture = self.root / "event_sync.request"
        self.start_owner()
        if not mcp:
            self.start_dav(scope=scope)

    def create(self, body=EVENT):
        return self.request(
            dav.EVENT,
            "PUT",
            body,
            **{"If-None-Match": "*", "Content-Type": "text/calendar"},
        )[0]

    def captured(self):
        payload = json.loads(self.capture.read_bytes())
        self.assertEqual(payload["MemberID"], "fixture-member")
        (change,) = payload["Events"]
        self.capture.unlink()
        return change

    def publish(self, change, packet=None):
        event = change["Event"]
        cards = event["SharedEventContent"]
        self.assertEqual([c["Type"] for c in cards], [2, 3])
        for tag in ("Private meeting", "My place", "Notes", "ATTENDEE"):
            self.assertNotIn(tag, json.dumps(change))
        self.assertTrue(all("BEGIN PGP SIGNATURE" in c["Signature"] for c in cards))
        record = {
            "ID": "e1",
            "CalendarID": "fixture-calendar",
            "IsOrganizer": 1,
            "SharedEvents": cards,
            "SharedKeyPacket": packet or event["SharedKeyPacket"],
        }
        self.save("event", {"Code": 1000, "Event": record})
        self.save(
            "events",
            {
                "Code": 1000,
                "Events": [
                    {"ID": "e1", "StartTime": 1798106400, "EndTime": 1798110000}
                ],
                "More": 0,
            },
        )
        return record

    def test_encrypted_roundtrip_and_replay_guards(self):
        self.start()
        self.assertEqual(self.create(), 201)
        change = self.captured()
        self.assertEqual(change["Overwrite"], 0)
        record = self.publish(change)
        status, headers, body = self.request(dav.EVENT)
        self.assertEqual(status, 200)
        self.assertIn(b"SUMMARY:Private meeting", body)
        guard = {"If-Match": headers["ETag"]}
        self.assertEqual(self.create(), 412)
        edited = body.replace(b"Private meeting", b"Edited title")
        cards = record["SharedEvents"]
        damaged = [dict(cards[0], Signature=cards[1]["Signature"]), cards[1]]
        self.save("event", {"Code": 1000, "Event": dict(record, SharedEvents=damaged)})
        self.assertEqual(self.request(dav.EVENT, "PUT", edited, **guard)[0], 400)
        self.save(
            "event",
            {
                "Code": 1000,
                "Event": dict(record, Attendees=[{"Email": "other@example.invalid"}]),
            },
        )
        self.assertEqual(self.request(dav.EVENT, "DELETE", **guard)[0], 400)
        self.assertFalse(self.capture.exists())
        self.save("event", {"Code": 1000, "Event": record})
        self.assertEqual(self.request(dav.EVENT, "PUT", edited, **guard)[0], 204)
        update = self.captured()
        self.assertEqual(update["ID"], "e1")
        self.assertNotIn("SharedKeyPacket", update["Event"])
        self.publish(update, record["SharedKeyPacket"])
        self.assertEqual(self.request(dav.EVENT, "DELETE", **guard)[0], 412)
        status, headers, body = self.request(dav.EVENT)
        self.assertEqual(status, 200)
        self.assertIn(b"SUMMARY:Edited title", body)
        self.assertIn(b"SEQUENCE:1", body)
        self.assertEqual(
            self.request(dav.EVENT, "DELETE", **{"If-Match": headers["ETag"]})[0], 204
        )
        self.assertEqual(self.captured(), {"ID": "e1", "DeletionReason": 0})

    def test_private_owner_approval_required(self):
        self.start(write=False)
        self.assertEqual(self.create(), 400)
        self.assertFalse(self.capture.exists())

    def test_device_approval_and_event_bounds(self):
        self.start(scope="calendar-write")
        self.assertEqual(self.request(dav.EVENT, "DELETE", **{"If-Match": "*"})[0], 403)
        self.assertEqual(
            self.create(
                EVENT.replace(
                    b"SUMMARY:", b"ATTENDEE:mailto:x@example.invalid\r\nSUMMARY:"
                )
            ),
            400,
        )
        self.assertEqual(self.create(EVENT.replace(b"20261224", b"20261226")), 409)
        self.assertEqual(self.create(EVENT.replace(b"UID:e1", b"UID:e2")), 409)
        self.assertFalse(self.capture.exists())

    def mcp(self, name, **args):
        scope = {
            "uid": os.getuid(),
            "token": dav.TOKEN,
            "services": ["calendar"],
            "grants": ["event_edit", "event_create"],
            "folders": ["INBOX"],
        }
        self.save("config", {"backend": "protonlite", "protonlite": scope})
        calls = [
            {
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18"},
            },
            {"method": "notifications/initialized"},
            {
                "id": 2,
                "method": "tools/call",
                "params": {"name": name, "arguments": args},
            },
        ]
        frames = "".join(
            json.dumps({"jsonrpc": "2.0", **record}) + "\n" for record in calls
        )
        reply = subprocess.run(
            [str(Path(os.environ["VULTIMAIL_BLOOD_BIN"]).resolve(strict=True))],
            cwd=self.root,
            env={
                "PATH": "",
                "CREDENTIALS_DIRECTORY": str(self.root),
                "VULTIMAIL_TEST_SOCKET": str(self.socket),
            },
            input=frames,
            text=True,
            capture_output=True,
            timeout=10,
            check=True,
        )
        return json.loads(reply.stdout.splitlines()[-1])["result"]

    @unittest.skipUnless(os.environ.get("VULTIMAIL_BLOOD_BIN"), "requires Blood worker")
    def test_pinned_worker_create_replace_delete(self):
        self.start(write=False, delete=False, mcp=True)
        ident = {"calendar_identity": dav.CALENDAR}
        self.assertTrue(
            self.mcp(
                "save_event", icalendar=EVENT.decode(), calendar_identity="0" * 64
            )["isError"]
        )
        self.assertTrue(self.mcp("save_event", icalendar=EVENT.decode())["isError"])
        self.assertFalse(self.capture.exists())
        created = self.mcp("save_event", icalendar=EVENT.decode(), **ident)
        handle = created["structuredContent"]["path"]
        self.assertEqual(len(handle), 64)
        record = self.publish(self.captured())
        listing = self.mcp(
            "list_events", start="20261224T000000Z", end="20261225T000000Z"
        )
        self.assertEqual(listing["structuredContent"]["items"][0]["event_id"], handle)
        saved = self.mcp("read_event", path=handle, **ident)["structuredContent"]
        updated = saved["content"].replace("Private meeting", "Changed")
        edited = self.mcp(
            "save_event", icalendar=updated, path=handle, etag=saved["etag"], **ident
        )
        self.assertEqual(edited["structuredContent"]["path"], handle)
        self.publish(self.captured(), record["SharedKeyPacket"])
        self.assertTrue(
            self.mcp("delete_event", event_id=handle, snapshot=saved["etag"], **ident)[
                "isError"
            ]
        )
        current = self.mcp("read_event", path=handle, **ident)["structuredContent"]
        self.assertIn("SUMMARY:Changed", current["content"])
        removed = self.mcp(
            "delete_event", event_id=handle, snapshot=current["etag"], **ident
        )
        self.assertTrue(removed["structuredContent"]["deleted"])
        self.assertEqual(self.captured(), {"ID": "e1", "DeletionReason": 0})

    def test_recurring_master_roundtrip_and_mismatched_exceptions(self):
        self.start()
        rule = b"FREQ=WEEKLY;BYDAY=MO,TH;COUNT=8"

        def make(rule):
            return EVENT.replace(b"SUMMARY:", b"RRULE:" + rule + b"\r\nSUMMARY:")

        for bad in (
            b"FREQ=WEEKLY;BYDAY=MO",
            b"FREQ=DAILY;COUNT=2;UNTIL=20261224T100000Z",
            b"FREQ=DAILY;INTERVAL=0",
            b"FREQ=DAILY\r\nEXDATE:20261224T110000Z",
            b"FREQ=DAILY\r\nRECURRENCE-ID:20261224T100000Z",
        ):
            self.assertEqual(self.create(make(bad)), 400)
            self.assertFalse(self.capture.exists())
        body = make(rule + b"\r\nEXDATE:20261228T100000Z")
        self.assertEqual(self.create(body), 201)
        record = self.publish(self.captured())
        self.assertIn("RRULE:" + rule.decode(), record["SharedEvents"][0]["Data"])
        record.update(RRule=rule.decode(), Exdates=[1798452000])
        self.save("event", {"Code": 1000, "Event": record})
        status, headers, content = self.request(dav.EVENT)
        self.assertEqual(status, 200)
        guard = {"If-Match": headers["ETag"]}
        self.assertIn(b"EXDATE:20261228T100000Z", content)
        for mismatch in (
            {"Exdates": []},
            {"RRule": "FREQ=DAILY"},
            {"RecurrenceID": 0},
        ):
            self.save("event", {"Code": 1000, "Event": dict(record, **mismatch)})
            self.assertEqual(self.request(dav.EVENT, "DELETE", **guard)[0], 400)
            self.assertFalse(self.capture.exists())
        self.save("event", {"Code": 1000, "Event": record})
        self.assertEqual(self.request(dav.EVENT, "PUT", EVENT, **guard)[0], 400)
        changed = content.replace(b"COUNT=8", b"COUNT=7")
        self.assertEqual(self.request(dav.EVENT, "PUT", changed, **guard)[0], 204)
        self.publish(self.captured(), record["SharedKeyPacket"])
        _, headers, updated = self.request(dav.EVENT)
        self.assertIn(b"COUNT=7", updated)
        self.assertIn(b"SEQUENCE:1", updated)
        self.assertEqual(self.request(dav.EVENT, "DELETE", **guard)[0], 412)
        self.assertEqual(
            self.request(dav.EVENT, "DELETE", **{"If-Match": headers["ETag"]})[0],
            204,
        )

    @unittest.skipUnless(os.environ.get("VULTIMAIL_BLOOD_BIN"), "requires Blood worker")
    def test_typed_series_creation_and_edit(self):
        self.start(write=False, delete=False, mcp=True)
        ident = {"calendar_identity": dav.CALENDAR}
        args = dict(
            title="Meet; at noon",
            start="20261224T100000Z",
            end="20261224T110000Z",
            rrule="FREQ=MONTHLY;COUNT=6",
            **ident,
        )
        self.assertTrue(self.mcp("create_event", timezone="Unknown", **args)["isError"])
        self.assertFalse(self.capture.exists())
        result = self.mcp("create_event", **args)
        handle = result["structuredContent"]["event_id"]
        record = self.publish(self.captured())
        saved = self.mcp("read_event", path=handle, **ident)["structuredContent"]
        self.assertIn(r"SUMMARY:Meet\; at noon", saved["content"])
        edit = dict(event_id=handle, snapshot=saved["etag"], **ident)
        self.assertTrue(
            self.mcp(
                "update_event", start="20261225T100000Z", end="20261225T110000Z", **edit
            )["isError"]
        )
        self.assertFalse(self.capture.exists())
        self.assertFalse(self.mcp("update_event", title="Updated", **edit)["isError"])
        self.publish(self.captured(), record["SharedKeyPacket"])
        saved = self.mcp("read_event", path=handle, **ident)["structuredContent"]
        self.assertIn("SUMMARY:Updated", saved["content"])
        self.assertIn("RRULE:FREQ=MONTHLY;COUNT=6", saved["content"])

    def test_detached_occurrence_guards_and_roundtrip(self):
        self.start()
        master = EVENT.replace(b"SUMMARY:", b"RRULE:FREQ=DAILY;COUNT=2\r\nSUMMARY:")
        child = (
            b"BEGIN:VEVENT\r\nUID:e1\r\nRECURRENCE-ID:20261224T100000Z\r\n"
            b"DTSTAMP:20261224T090000Z\r\nDTSTART:20261224T130000Z\r\n"
            b"DTEND:20261224T140000Z\r\nSUMMARY:New time\r\nEND:VEVENT\r\n"
        )

        def series(part):
            return master.replace(b"END:VCALENDAR", part + b"END:VCALENDAR")

        for invalid in (
            child + child,
            child.replace(b"UID:e1", b"UID:e2"),
            child.replace(b"RECURRENCE-ID:", b"RECURRENCE-ID;RANGE=THISANDFUTURE:"),
            child.replace(b"20261224T100000Z", b"20261224T100001Z"),
            child.replace(b"SUMMARY:", b"RRULE:FREQ=DAILY\r\nSUMMARY:"),
            child.replace(b"SUMMARY:", b"ATTENDEE:mailto:t@example.invalid\r\nSUMMARY:"),
        ):
            self.assertEqual(self.create(series(invalid)), 400)
            self.assertFalse(self.capture.exists())

        self.save(
            "event_sync",
            {
                "Code": 1001,
                "Responses": [
                    {"Response": {"Code": 1000, "Event": {"ID": eid}}}
                    for eid in ("e1", "detached-one")
                ],
            },
        )
        self.assertEqual(self.create(series(child)), 201)
        first, second = json.loads(self.capture.read_bytes())["Events"]
        self.capture.unlink()
        self.assertNotIn("New time", json.dumps(second))
        self.publish(first)
        event = second["Event"]
        signed = event["SharedEventContent"]
        self.assertIn("RECURRENCE-ID:20261224T100000Z", signed[0]["Data"])
        detached = {
            "ID": "detached-one",
            "CalendarID": "fixture-calendar",
            "IsOrganizer": 1,
            "SharedEvents": signed,
            "SharedKeyPacket": event["SharedKeyPacket"],
            "RecurrenceID": 1798106400,
        }
        self.save("detached_one", {"Code": 1000, "Event": detached})
        self.save(
            "events",
            {
                "Code": 1000,
                "Events": [
                    {"ID": "detached-one", "RecurrenceID": 1798106400},
                    {"ID": "e1", "StartTime": 1798106400, "EndTime": 1798110000},
                ],
                "More": 0,
            },
        )
        status, headers, value = self.request(dav.EVENT)
        self.assertEqual(status, 200)
        self.assertEqual(value.count(b"BEGIN:VEVENT"), 2)
        self.assertIn(b"SUMMARY:New time", value)
        guard = {"If-Match": headers["ETag"]}
        latest = value.replace(b"New time", b"New title")
        self.assertEqual(self.request(dav.EVENT, "PUT", latest, **guard)[0], 204)
        first, second = json.loads(self.capture.read_bytes())["Events"]
        self.capture.unlink()
        self.assertEqual(second["ID"], "detached-one")
        detached["SharedEvents"] = second["Event"]["SharedEventContent"]
        self.save("detached_one", {"Code": 1000, "Event": detached})
        self.assertEqual(self.request(dav.EVENT, "PUT", latest, **guard)[0], 412)
        self.assertFalse(self.capture.exists())
        _, headers, value = self.request(dav.EVENT)
        self.assertIn(b"SUMMARY:New title", value)
        guard = {"If-Match": headers["ETag"]}
        self.assertEqual(self.request(dav.EVENT, "PUT", master, **guard)[0], 204)
        first, second = json.loads(self.capture.read_bytes())["Events"]
        self.assertEqual(second, {"ID": "detached-one", "DeletionReason": 0})
