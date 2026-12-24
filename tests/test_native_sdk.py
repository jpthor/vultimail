"""Offline parity of the in-tree ProtonLite Python and Blood implementations."""

import random
import unittest
from unittest.mock import patch

try:
    from protonlite import _blood
except ImportError:
    _blood = None

if _blood and _blood.available():
    from protonlite import calendar, client, contacts, drive, htmltext, operations
    from protonlite.errors import ProtonError


@unittest.skipUnless(
    _blood and _blood.available(), "build the in-tree ProtonLite library"
)
class SdkParity(unittest.TestCase):
    def compare(self, func, *args, **kwargs):
        with patch.object(_blood, "available", return_value=False):
            expected = func(*args, **kwargs)
        with patch.object(_blood, "call", wraps=_blood.call) as native:
            actual = func(*args, **kwargs)
        self.assertTrue(native.called, func.__name__)
        self.assertEqual(expected, actual)
        self.assertIs(type(expected), type(actual))
        return actual

    def test_text_and_calendar_roundtrips(self):
        rng = random.Random(12)
        for size in (0, 1, 2, 71, 72, 73, 74, 75, 76, 77, 149, 150, 300, 10000):
            text = "".join(rng.choices("abc 雪☃🙂\t;:,\\", k=size))
            line = self.compare(calendar._fold, text)
            self.assertTrue(
                all(len(chunk.encode()) <= 75 for chunk in line.split("\r\n"))
            )
            for module in (calendar, contacts):
                self.assertEqual(self.compare(module._unfold, line), [text])
                escaped = self.compare(module._escape, text + "\nend")
                self.assertEqual(
                    self.compare(module._unescape, escaped), text + "\nend"
                )
                self.compare(module._unfold, "A\n B\r\n\tC\n\nD\n")
                self.compare(module._unescape, "a\\N\\n\\;\\x\\雪\\")
        attendee = self.compare(
            calendar.attendee_property, "guest@example.invalid", "T"
        )
        card = self.compare(
            calendar.vevent,
            "test-uid",
            [
                ('ORGANIZER;CN="Test User"', "mailto:test@example.invalid"),
                ("SUMMARY", "a,b;c\n🎉" * 20),
                ("DTSTART;TZID=Europe/Paris", "20241224T130000"),
                ("RRULE", "FREQ=DAILY;COUNT=2"),
                ("LOCATION", "one:two"),
                attendee,
            ],
        )
        fields = self.compare(calendar._fields, card)
        self.assertEqual(fields["ORGANIZER"], "Test User")
        self.compare(
            calendar._fields,
            "ORGANIZER:mailto:guest@example.invalid\nSUMMARY:a\nSUMMARY:b",
        )
        self.compare(calendar.vevent, "uid", [])

    def test_contact_privacy_split_and_exact_numbers(self):
        args = {
            "uid": "test",
            "name": "雪, A;\nB",
            "emails": ["alice@example.invalid", "ALICE@example.invalid"],
            "phones": ["+44 (0)20 001", "0001223;ext=45"],
            "org": "one;two",
            "title": "Example\nTitle",
            "note": "a:b;🔑,\\end",
        }
        signed, private = self.compare(contacts.build_contact_cards, **args)
        self.assertNotIn("TEL", signed)
        self.assertNotIn("EMAIL", private)
        self.assertEqual(
            self.compare(contacts.parse_vcard, private)["phones"], args["phones"]
        )
        self.compare(contacts.parse_vcard, signed + private)
        self.compare(
            contacts.parse_vcard,
            "FN:A\nFN:B\nitem1.TEL;TYPE=HOME:00\n 99\nTEL:0099\nORG:;;\n",
        )
        self.compare(contacts.build_contact_cards, uid="u", name="No private fields")

    def test_message_text(self):
        for body in (
            "",
            "  ",
            "\n\r\n\n",
            "a&b\n\n<p>text</p>",
            "\u2003x\r\ny\u2028\u0085 z\n",
            "  <!DOCTYPE Html>\n",
            "X" * 196 + "<body>",
            "☃" * 190 + "<BODY>",
            "<HTML>\n<script>text</script>",
            "\u001dA\u001f\nB\u000cC",
        ):
            self.compare(htmltext.plaintext_to_html, body)
            self.compare(htmltext.collapse, body)
            self.compare(htmltext.looks_like_html, body)
            self.compare(htmltext.looks_like_html, body, "text/HTML")
            for fmt in ("Auto", "html", "text"):
                self.compare(htmltext.render_body, body, fmt)
        with self.assertRaises(ValueError):
            htmltext.render_body("body", "unknown")

    def test_calendar_windows(self):
        step = 93 * 86400
        for start, end in [
            (1, 1),
            (1, -1),
            (-1, step),
            (0, step),
            (0, step + 1),
            (10, 8 * step),
        ]:
            self.compare(client._window_slices, start, end)
            self.compare(calendar._overlaps, start, end, 0, 15)

    def test_provider_identifiers_and_batch_results(self):
        for value in ("X_=-55", "A" * 512):
            self.compare(operations.identifier, value)
        for bad in (None, 123, "", "A" * 513, "x/y", "\x00", "ñ"):
            with self.assertRaises(ProtonError):
                operations.identifier(bad)
        for replies in ([], [1000], [1000, 1000], [1000, 5000]):
            payload = {"Responses": [{"Response": {"Code": v}} for v in replies]}
            self.compare(client.ProtonMail._batch_ok, payload, 2)
            if replies == [1000, 1000]:
                self.compare(operations.batch_success, payload, 2)
            else:
                with self.assertRaises(ProtonError):
                    operations.batch_success(payload, 2)
        self.compare(operations.batch_success, {"Code": 1000}, 2)

    def test_drive_scope_and_revision(self):
        check = drive.DriveReader._check_file
        folder = {"Type": 1, "LinkID": "root"}
        file = {
            "Type": 2,
            "LinkID": "child",
            "FileProperties": {"ActiveRevision": {"ID": "v1"}},
        }
        self.compare(check, folder, "root", "DIRECTORY")
        self.compare(check, file, "child", "v1")
        self.assertIsNone(check(file, "", ""))
        for child, link, rev in (
            (folder, "other", "DIRECTORY"),
            (file, "child", "v2"),
            (file, "", "v1"),
            (file, "child", "DIRECTORY"),
            (folder, "root", "v1"),
        ):
            with self.assertRaises(ProtonError):
                check(child, link, rev)

    def test_invitation_and_reply(self):
        params = {
            "uid": "sample",
            "dtstamp": "20260624T014500Z",
            "dtstart": "20260625T110000Z",
            "dtend": "20260625T120000Z",
            "summary": "Café, sweets;" * 10,
            "location": "East, Building A",
            "description": "Hello\nline2",
            "organizer_email": "host@example.invalid",
            "attendees": [("one@example.invalid", "A=B"), ("two@example.invalid", "B")],
        }
        for options in (
            {},
            {"method": "CANCEL", "sequence": 2},
            {"rrule": "FREQ=DAILY;COUNT=2", "timezone": "Europe/Paris"},
        ):
            msg = self.compare(calendar.build_invite_ics, **params, **options)
            invite = self.compare(calendar.parse_invite, msg)
            attendee = invite["attendees"][0]
            self.assertEqual(attendee["token"], "A=B")
            self.compare(
                calendar.build_reply_ics,
                uid=invite["uid"],
                organizer_email=invite["organizer"],
                attendee_email=attendee["email"],
                token=attendee["token"],
                partstat="ACCEPTED",
                dtstamp=params["dtstamp"],
                timing=invite["timing"],
                summary=invite["summary"],
            )
        self.compare(
            calendar.parse_invite, "UID:test\nATTENDEE:mailto:person@example.invalid"
        )

    def test_mail_list_queries(self):
        from unittest.mock import Mock

        api = Mock()
        api.get.return_value = {"Messages": []}
        mailbox = client.ProtonMail(api)
        for label in [*client.SYSTEM_LABELS, 'custom "label"']:
            for options in (
                {},
                {"page": -2, "limit": 0},
                {
                    "page": 2,
                    "limit": 500,
                    "sender": "sender@example.invalid",
                    "recipient": "person@example.invalid",
                    "keyword": "☃",
                    "subject": "a\\b",
                    "unread_only": True,
                    "conversation_id": "C",
                    "has_attachments": True,
                },
            ):
                with patch.object(_blood, "available", return_value=False):
                    mailbox.list_messages(label=label, **options)
                expected = api.get.call_args
                api.get.reset_mock()
                with patch.object(_blood, "call", wraps=_blood.call) as native:
                    mailbox.list_messages(label=label, **options)
                self.assertTrue(native.called)
                self.assertEqual(api.get.call_args, expected)

    def test_bad_values_do_not_weaken_request_preconditions(self):
        from unittest.mock import Mock

        check = drive.DriveReader._check_file
        for invalid in (None, [], {}, False, 0, 1):
            with self.assertRaises(ProtonError):
                check({}, invalid, "")
            with self.assertRaises(ProtonError):
                check({}, "", invalid)
            self.assertFalse(
                _blood.call(
                    "drive._check_file",
                    child={},
                    expected_link=invalid,
                    expected_revision=invalid,
                )
            )
        mailbox = client.ProtonMail(Mock())
        for invalid in (
            {"sender": 1},
            {"recipient": []},
            {"page": "2"},
            {"label": None},
        ):
            with self.assertRaises(ValueError):
                mailbox.list_messages(**invalid)
        mailbox.api.get.assert_not_called()
        with self.assertRaises(ValueError):
            calendar.vevent(None, [])
        with self.assertRaises(ValueError):
            contacts.build_contact_cards(name="A", phones=[123])
