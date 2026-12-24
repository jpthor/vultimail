"""Public, deterministic input for the mock-linked native service only."""

import hashlib
import json
from pathlib import Path

TOKEN = "a" * 64
FINGERPRINT = "A" * 40
SESSION = f"protonlite-session.{FINGERPRINT}.gpg"
ADDRESS = "fixture@example.invalid"


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


def prepare(folder, expired=False):
    root = Path(folder)
    root.chmod(0o700)
    files = {
        "policy.json": {
            "fingerprint": FINGERPRINT,
            "token": TOKEN,
            "user_id": "fixture-owner",
            "address": ADDRESS,
            "calendar_id": "fixture-calendar",
            "contacts": True,
            "mail": True,
            "blocked_senders": [],
        },
        SESSION: {
            "version": 1,
            "uid": "fixture-uid",
            "username": ADDRESS,
            "access_token": "expired-token" if expired else "fixture-access",
            "refresh_token": "fixture-refresh",
            "salted_key_pass": "",
        },
        "users.json": {"Code": 1000, "User": {"ID": "fixture-owner"}},
        "addresses.json": {
            "Code": 1000,
            "Addresses": [{"Email": ADDRESS, "Status": 1, "ID": "fixture-address"}],
        },
        "refresh.json": {
            "Code": 1000,
            "UID": "fixture-uid",
            "AccessToken": "fixture-rotated",
            "RefreshToken": "fixture-next",
        },
        "messages.json": {
            "Code": 1000,
            "Messages": [
                {
                    "ID": "m1",
                    "Sender": {"Address": ADDRESS},
                    "Time": 1735689600,
                    "Subject": "Synthetic message",
                    "Unread": 1,
                    "LabelIDs": ["0"],
                }
            ],
        },
        "contacts.json": {"Code": 1000, "Total": 1, "Contacts": [{"ID": "c1"}]},
        "contact.json": {
            "Code": 1000,
            "Contact": {
                "ID": "c1",
                "Cards": [
                    {
                        "Type": 0,
                        "Data": "BEGIN:VCARD\r\nVERSION:3.0\r\nUID:c1\r\nFN:Zoë & Mei\r\nEMAIL:demo@example.invalid\r\nEND:VCARD\r\n",
                    }
                ],
            },
        },
        "calendars.json": {"Code": 1000, "Calendars": [{"ID": "fixture-calendar"}]},
        "events.json": {
            "Code": 1000,
            "Events": [{"ID": "e1", "StartTime": 1798106400, "EndTime": 1798110000}],
            "More": 0,
        },
        "event.json": {
            "Code": 1000,
            "Event": {
                "ID": "e1",
                "CalendarID": "fixture-calendar",
                "SharedEvents": [
                    {
                        "Type": 0,
                        "Data": "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//VultiMail//DAV Fixture//EN\r\nBEGIN:VEVENT\r\nUID:e1\r\nDTSTAMP:20261224T080000Z\r\nDTSTART:20261224T100000Z\r\nDTEND:20261224T110000Z\r\nSUMMARY:Fixture meeting\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n",
                    }
                ],
            },
        },
    }
    for key, value in files.items():
        path = root / key
        path.write_text(json.dumps(value))
        path.chmod(0o600)
    return {"VULTIMAIL_AUTH_DIR": str(root), "VULTIMAIL_MOCK_DIR": str(root)}
