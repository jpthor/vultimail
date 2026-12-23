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
            {"rrule": "FREQ=DAILY"},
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
            "RRULE:FREQ=DAILY",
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

    def existing(self):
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
