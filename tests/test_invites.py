"""Offline owner tests against the installed, pinned SDK. No Proton session."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

try:
    import protonlite
except ModuleNotFoundError:
    protonlite = None
else:
    from protonlite import calendar
    from protonlite.client import _snapshot
    from protonlite_provider.provider import ProtonProvider

    from deploy import calendar_invites


class Deadline(BaseException):
    pass


SENDER = "owner@example.org"
GUEST = "guest@example.org"
START = "20261223T120000Z"
END = "20261223T130000Z"


@unittest.skipUnless(protonlite, "Run in the owner SDK environment")
class InviteTests(unittest.TestCase):
    def setUp(self):
        self.policy = dict(
            services=["calendar"],
            grants=["send", "event_create", "event_edit"],
            senders=[SENDER],
            calendar_id="main",
            calendars={"family": "shared"},
        )
        self.client = client = protonlite.ProtonMail(Mock())
        self.reader = ProtonProvider(client, self.policy)
        client.send = Mock()
        client.list_calendars = Mock(
            return_value=[
                {
                    "ID": "shared",
                    "Members": [dict(AddressID="mine", ID="member", Email=SENDER)],
                }
            ]
        )
        client.addresses = Mock(
            return_value=[dict(ID="mine", Email=SENDER, Status=1, Send=1, Keys=[{}])]
        )
        client._keys_for_address = Mock(return_value=["signer"])
        client._calendar_keyring = Mock(return_value=SimpleNamespace(armored="key"))
        client._recipient_public_key = Mock(return_value=None)
        client.canonical_emails = Mock(return_value={})
        client.api.put.return_value = {
            "Responses": [{"Response": {"Code": 1000, "Event": {"ID": "event"}}}]
        }
        for name, value in (
            ("encrypt_card", ("data", "signature")),
            ("detached_signature", "signature"),
            ("wrap_session_key", "packet"),
            ("recover_session_key", b"key"),
        ):
            p = patch.object(calendar, name, return_value=value)
            p.start()
            self.addCleanup(p.stop)
        self.base = dict(sender=SENDER, attendees=[GUEST])
        self.create = dict(
            self.base, title="Meeting", calendar="family", start=START, end=END
        )
        self.ics = calendar.vevent(
            "original", [("DTSTART", START), ("DTEND", END), ("SUMMARY", "Review")]
        )

    def call(self, fields, action="create_event"):
        return calendar_invites.schedule(
            self.reader, Deadline, action=action, fields=fields
        )

    def confirm(self, fields, action="create_event"):
        consent = self.call(fields, action)
        self.client.api.put.assert_not_called()
        self.client.send.assert_not_called()
        return self.call(dict(fields, confirmation=consent["confirmation"]), action)

    def test_shared_create_and_mail(self):
        reply = self.confirm(self.create)
        self.assertEqual(reply["delivery"], "submitted")
        self.assertEqual(self.reader.event_ref(reply["path"]), ("shared", "event"))
        self.assertEqual(
            self.client.api.put.call_args.args[0], "/calendar/v1/shared/events/sync"
        )
        self.client.send.assert_called_once()
        sent = self.client.send.call_args.kwargs
        self.assertEqual(sent["from_address"], SENDER)
        self.assertEqual(sent["to"], [GUEST])
        (attachment,) = sent["attachments"]
        self.assertEqual(attachment["mime"], "text/calendar; method=REQUEST")
        self.assertIn(b"METHOD:REQUEST", attachment["data"])
        self.assertIn(b"mailto:guest@example.org", attachment["data"])

    def test_policy_and_input(self):
        for changes in (
            {"sender": "another@example.org"},
            {"attendees": []},
            {"attendees": [GUEST, GUEST.upper()]},
            {"attendees": [GUEST + "\nBcc:test@example.org"]},
            {"rrule": "FREQ=MINUTELY"},
            {"calendar": "outside"},
        ):
            with self.assertRaises((PermissionError, ValueError, KeyError)):
                self.call(dict(self.create, **changes))
        for grant in ("send", "event_create"):
            with patch.dict(
                self.policy, grants=[g for g in self.policy["grants"] if g != grant]
            ):
                with self.assertRaises(PermissionError):
                    self.call(self.create)
                with self.assertRaises(PermissionError):
                    self.call(
                        dict(self.base, icalendar=self.ics, calendar="family"),
                        "save_event",
                    )
        self.client.api.put.assert_not_called()
        self.client.send.assert_not_called()

    def test_one_use_expiry_and_binding(self):
        for changes in (
            {"attendees": ["other@example.org"]},
            {"description": "changed"},
        ):
            token = self.call(self.create)["confirmation"]
            confirmed = dict(self.create, confirmation=token)
            with self.assertRaises(PermissionError):
                self.call(dict(confirmed, **changes))
            with self.assertRaises(PermissionError):
                self.call(confirmed)
        with patch.object(calendar_invites.time, "monotonic", return_value=0):
            token = self.call(self.create)["confirmation"]
        with (
            patch.object(calendar_invites.time, "monotonic", return_value=301),
            self.assertRaises(PermissionError),
        ):
            self.call(dict(self.create, confirmation=token))
        self.client.api.put.assert_not_called()
        self.client.send.assert_not_called()

    def test_raw_uid_and_no_hidden_audience(self):
        fields = dict(self.base, icalendar=self.ics, calendar="family")
        for extra in [
            "ATTENDEE:mailto:other@example.org",
            "ORGANIZER:mailto:other@example.org",
            "RRULE:FREQ=DAILY;COUNT=0",
            "UID:other",
            "DTSTART:" + START,
        ]:
            with self.assertRaises((PermissionError, ValueError)):
                self.call(
                    dict(
                        fields,
                        icalendar=self.ics.replace(
                            "END:VEVENT", extra + "\r\nEND:VEVENT"
                        ),
                    ),
                    "save_event",
                )
        self.confirm(fields, "save_event")
        self.assertIn(
            b"UID:original", self.client.send.call_args.kwargs["attachments"][0]["data"]
        )

    def test_partial_success_is_not_replayed(self):
        self.client.send.side_effect = Deadline()
        token = self.call(self.create)["confirmation"]
        fields = dict(self.create, confirmation=token)
        reply = self.call(fields)
        self.assertTrue(reply["event_saved"])
        self.assertEqual(reply["delivery"], "unconfirmed")
        with self.assertRaises(PermissionError):
            self.call(fields)
        self.client.api.put.assert_called_once()
        self.client.send.assert_called_once()

    def test_no_mail_after_write_failure(self):
        self.client.api.put.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.confirm(self.create)
        self.client.send.assert_not_called()

    def existing(self, rule="", **overrides):
        token = calendar.attendee_token("original", GUEST)
        raw = dict(
            ID="event",
            IsOrganizer=1,
            SharedKeyPacket="ZGF0YQ==",
            StartTime=1798027200,
            EndTime=1798030800,
            AttendeesInfo={"Attendees": [dict(Token=token, Status=1, Comment="yes")]},
            SharedEvents=[
                dict(
                    Type=2,
                    Data=calendar.vevent(
                        "original",
                        [
                            ("DTSTART", START),
                            ("DTEND", END),
                            ("SEQUENCE", "3"),
                            *([("RRULE", rule)] if rule else []),
                            ("ORGANIZER", "mailto:" + SENDER),
                        ],
                    ),
                ),
                dict(Type=3, Data="ZGF0YQ=="),
            ],
            AttendeesEvents=[
                dict(
                    Type=2,
                    Data=calendar.vevent(
                        "original", [calendar.attendee_property(GUEST, token)]
                    ),
                )
            ],
        )
        p = patch.object(
            calendar.crypto,
            "decrypt_attachment",
            return_value=calendar.vevent("original", [("SUMMARY", "Old")]).encode(),
        )
        p.start()
        self.addCleanup(p.stop)
        raw.update(overrides)
        self.client._raw_event = Mock(return_value=raw)
        path = self.reader.handle(("calendar", "family", "shared"), "event")
        return dict(
            self.base,
            event_id=path,
            snapshot=_snapshot(raw),
            attendees=[GUEST, "extra@example.org"],
        )

    def test_update_preserves_responses_and_increments_sequence(self):
        fields = self.existing()
        for change in ({"snapshot": "stale"}, {"attendees": ["extra@example.org"]}):
            with self.assertRaises((ValueError, PermissionError)):
                self.call(dict(fields, **change), "update_event")
        self.confirm(dict(fields, title="Changed"), "update_event")
        body = self.client.api.put.call_args.kwargs["json_body"]["Events"][0]["Event"]
        self.assertEqual([r["Status"] for r in body["Attendees"]], [1, 0])
        self.assertEqual(body["Attendees"][0]["Comment"], "yes")
        self.assertIn("SEQUENCE:4", body["SharedEventContent"][0]["Data"])
        self.assertIn(
            b"SEQUENCE:4", self.client.send.call_args.kwargs["attachments"][0]["data"]
        )

    def test_save_existing_requires_same_uid(self):
        fields = self.existing()
        fields.update(
            path=fields.pop("event_id"),
            etag=fields.pop("snapshot"),
            calendar="family",
            icalendar=self.ics,
        )
        with self.assertRaises(ValueError):
            self.call(
                dict(fields, icalendar=self.ics.replace("original", "other")),
                "save_event",
            )
        self.assertTrue(self.confirm(fields, "save_event")["updated"])

    def test_recurring_local_request_preserves_wall_clock(self):
        fields = dict(
            self.create,
            start="20270328T090000",
            end="20270328T100000",
            timezone="Australia/Sydney",
            rrule="FREQ=WEEKLY;COUNT=6",
        )
        preview = self.call(fields)["preview"]
        self.assertEqual(preview["scope"], "entire_series")
        self.assertEqual(preview["timezone"], "Australia/Sydney")
        self.confirm(fields)
        body = self.client.api.put.call_args.kwargs["json_body"]["Events"][0]["Event"]
        for card in (
            body["SharedEventContent"][0]["Data"],
            self.client.send.call_args.kwargs["attachments"][0]["data"].decode(),
        ):
            self.assertIn("DTSTART;TZID=Australia/Sydney:20270328T090000", card)
            self.assertIn("DTEND;TZID=Australia/Sydney:20270328T100000", card)
            self.assertIn("RRULE:FREQ=WEEKLY;COUNT=6", card)

    def test_recurring_save_calendar(self):
        ics = self.ics.replace("END:VEVENT", "RRULE:FREQ=WEEKLY;COUNT=3\r\nEND:VEVENT")
        self.confirm(dict(self.base, calendar="family", icalendar=ics), "save_event")
        body = self.client.api.put.call_args.kwargs["json_body"]["Events"][0]["Event"]
        self.assertIn(
            "RRULE:FREQ=WEEKLY;COUNT=3", body["SharedEventContent"][0]["Data"]
        )
        self.assertIn(
            b"RRULE:FREQ=WEEKLY;COUNT=3",
            self.client.send.call_args.kwargs["attachments"][0]["data"],
        )

    def test_update_series_rejects_reschedule_and_keeps_rule(self):
        fields = self.existing(rule="FREQ=WEEKLY;COUNT=8")
        with self.assertRaises(ValueError):
            self.call(
                dict(fields, start="20261224T120000Z", end="20261224T130000Z"),
                "update_event",
            )
        self.confirm(dict(fields, title="Series"), "update_event")
        mail = self.client.send.call_args.kwargs["attachments"][0]["data"]
        self.assertIn(b"RRULE:FREQ=WEEKLY;COUNT=8", mail)
        self.assertIn(b"SEQUENCE:4", mail)

    def test_one_removed_guest_and_one_added(self):
        fields = dict(
            self.existing(),
            attendees=["new@example.org"],
            remove_attendees=[GUEST],
            title="New title",
            description="New details",
        )
        preview = self.call(fields, "update_event")["preview"]
        self.assertEqual(preview["cancellation"]["recipients"], [GUEST])
        self.assertFalse(preview["cancellation"]["delete_event"])
        reply = self.confirm(fields, "update_event")
        body = self.client.api.put.call_args.kwargs["json_body"]["Events"][0]["Event"]
        self.assertEqual(body["RemovedAttendeeAddresses"], [GUEST])
        self.assertEqual(len(body["Attendees"]), 1)
        self.assertEqual(
            reply["notifications"], {"cancel": "submitted", "request": "submitted"}
        )
        cancel, request = [call.kwargs for call in self.client.send.call_args_list]
        self.assertEqual(cancel["to"], [GUEST])
        self.assertEqual(
            cancel["attachments"][0]["mime"], "text/calendar; method=CANCEL"
        )
        data = cancel["attachments"][0]["data"]
        self.assertIn(b"METHOD:CANCEL", data)
        self.assertIn(b"SEQUENCE:4", data)
        self.assertNotIn(b"STATUS:CANCELLED", data)
        self.assertNotIn(b"New details", data)
        self.assertNotIn(b"new@example.org", data)
        self.assertEqual(request["to"], ["new@example.org"])
        self.assertNotIn(GUEST.encode(), request["attachments"][0]["data"])

    def test_save_removes_all_guests_without_deleting(self):
        fields = self.existing()
        result = self.confirm(
            dict(
                calendar="family",
                path=fields["event_id"],
                etag=fields["snapshot"],
                icalendar=self.ics,
                sender=SENDER,
                attendees=[],
                remove_attendees=[GUEST],
            ),
            "save_event",
        )
        self.assertTrue(result["updated"])
        self.assertEqual(result["notifications"], {"cancel": "submitted"})
        event = self.client.api.put.call_args.kwargs["json_body"]["Events"][0]["Event"]
        self.assertEqual(event["Attendees"], [])
        self.assertEqual(event["RemovedAttendeeAddresses"], [GUEST])
        self.client.send.assert_called_once()

    def test_removal_requires_matching_explicit_guest_and_confirmation(self):
        fields = self.existing()
        for removed in (["not-invited@example.org"], [GUEST], [GUEST.upper()]):
            with self.assertRaises((ValueError, PermissionError)):
                self.call(dict(fields, remove_attendees=removed), "update_event")
        edit = dict(fields, attendees=[], remove_attendees=[GUEST])
        token = self.call(edit, "update_event")["confirmation"]
        with self.assertRaises(PermissionError):
            self.call(
                dict(fields, attendees=[GUEST], confirmation=token), "delete_event"
            )
        self.client.api.put.assert_not_called()
        self.client.send.assert_not_called()

    def test_cancel_entire_series_requires_exact_audience(self):
        fields = self.existing(rule="FREQ=WEEKLY;COUNT=4")
        with self.assertRaises(PermissionError):
            self.call(fields, "delete_event")
        fields["attendees"] = [GUEST]
        preview = self.call(fields, "delete_event")["preview"]
        self.assertTrue(preview["cancellation"]["delete_event"])
        self.assertEqual(preview["scope"], "entire_series")
        self.client.api.put.return_value["Code"] = 1001
        self.client.list_calendars.return_value[0]["Members"].insert(
            0, dict(ID="other", AddressID="foreign")
        )
        result = self.confirm(fields, "delete_event")
        self.assertTrue(result["deleted"])
        payload = self.client.api.put.call_args.kwargs["json_body"]
        self.assertEqual(payload["MemberID"], "member")
        self.assertEqual(payload["Events"], [{"ID": "event", "DeletionReason": 0}])
        self.client.send.assert_called_once()
        data = self.client.send.call_args.kwargs["attachments"][0]["data"]
        for prop in (
            b"METHOD:CANCEL",
            b"STATUS:CANCELLED",
            b"SEQUENCE:4",
            b"UID:original",
        ):
            self.assertIn(prop, data)
        self.assertNotIn(b"RECURRENCE-ID", data)

    def test_cancel_foreign_or_exception_fails_closed(self):
        for changes in (
            {"IsOrganizer": 0},
            {"RecurrenceID": 1798027200},
            {"Exdates": [1798027200]},
        ):
            fields = dict(self.existing(**changes), attendees=[GUEST])
            with self.assertRaises((ValueError, protonlite.ProtonError)):
                self.confirm(fields, "delete_event")
        self.client.api.put.assert_not_called()
        self.client.send.assert_not_called()

    def test_rejected_delete_sends_no_mail(self):
        fields = dict(self.existing(), attendees=[GUEST])
        self.client.api.put.return_value = {
            "Code": 1001,
            "Responses": [{"Response": {"Code": 2500}}],
        }
        with self.assertRaises(ValueError):
            self.confirm(fields, "delete_event")
        self.client.send.assert_not_called()

    def test_removal_reports_partial_delivery(self):
        fields = dict(
            self.existing(), attendees=["other@example.org"], remove_attendees=[GUEST]
        )
        self.client.send.side_effect = [None, Deadline()]
        result = self.confirm(fields, "update_event")
        self.assertTrue(result["event_saved"])
        self.assertEqual(result["delivery"], "unconfirmed")
        self.assertEqual(
            result["notifications"], {"cancel": "submitted", "request": "unconfirmed"}
        )
        self.client.api.put.assert_called_once()
        self.assertEqual(self.client.send.call_count, 2)

    def test_legacy_sdk_rejects_new_notifications(self):
        with patch.object(calendar_invites, "__version__", "0.4.0+jpthor.12.vulti1"):
            self.assertTrue(self.call(self.create)["requires_confirmation"])
            with self.assertRaises(PermissionError):
                self.call(dict(self.create, rrule="FREQ=WEEKLY"))
            with self.assertRaises(PermissionError):
                self.call(dict(self.existing(), attendees=[GUEST]), "delete_event")
        self.client.api.put.assert_not_called()
        self.client.send.assert_not_called()
