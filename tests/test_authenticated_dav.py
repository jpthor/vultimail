"""Loopback-only authenticated owner + DAV integration with mock transport."""

import base64
import http.client
import json
import os
import secrets
import selectors
import subprocess
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from auth_fixture import ADDRESS, TOKEN, digest, prepare

DAV = os.environ.get("VULTIDAV_BLOOD_BIN")
MOCK = os.environ.get("VULTIMAIL_AUTH_MOCK_BIN")
CONTACT = "/vulti/contacts/" + digest("c1") + ".vcf"
EVENT = "/vulti/default/" + digest("e1") + ".ics"
ACCOUNT = digest('["account","fixture-owner"]')
CALENDAR = digest('["calendar","fixture-owner","fixture-calendar"]')


@unittest.skipUnless(MOCK and DAV, "build mock-linked native owner and Blood DAV")
class AuthenticatedDAV(unittest.TestCase):
    def setUp(self):
        self.assertEqual(Path(MOCK).resolve().name, "vultimail-auth-mock")
        temp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = prepare(self.root)
        self.socket = self.root / "socket"
        self.auth = (
            "Basic "
            + base64.b64encode(("vulti:" + secrets.token_urlsafe(32)).encode()).decode()
        )

    def start_owner(self):
        owner = subprocess.Popen([MOCK], env=self.env, stdin=subprocess.DEVNULL)
        self.addCleanup(owner.wait, timeout=5)
        self.addCleanup(owner.terminate)
        deadline = time.monotonic() + 8
        while not self.socket.is_socket():
            self.assertIsNone(owner.poll())
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)
        return owner

    def start_dav(self, account=ACCOUNT, calendar=CALENDAR, scope="all"):
        config = {
            "socket": str(self.socket),
            "uid": os.getuid(),
            "token": TOKEN,
            "account_identity": account,
            "calendar_identity": calendar,
            "address": ADDRESS,
            "start": "20261224T000000Z",
            "end": "20261225T000000Z",
            "devices": [{"authorization_sha256": digest(self.auth), "scope": scope}],
        }
        config_file = self.root / "config.json"
        config_file.write_text(json.dumps(config))
        config_file.chmod(0o600)
        server = subprocess.Popen(
            [DAV],
            env={"VULTIDAV_CONFIG_DIR": str(self.root)},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
        )
        self.addCleanup(server.stdout.close)
        self.addCleanup(server.wait, timeout=5)
        self.addCleanup(server.terminate)
        with selectors.DefaultSelector() as selector:
            selector.register(server.stdout, selectors.EVENT_READ)
            self.assertTrue(selector.select(timeout=5))
            self.port = int(server.stdout.readline())

    def request(self, path, method="GET", body=b"", **headers):
        http_conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=8)
        try:
            http_conn.request(
                method,
                path,
                body=body,
                headers={"Authorization": self.auth, "Depth": "1", **headers},
            )
            response = http_conn.getresponse()
            return response.status, response.headers, response.read()
        finally:
            http_conn.close()

    def encrypted_records(self):
        subprocess.run(
            [
                "go",
                "test",
                "-mod=readonly",
                "-tags",
                "vmfixture",
                "-run",
                "^TestRecordFixture$",
                "-count=1",
                ".",
            ],
            cwd=Path(__file__).resolve().parents[1] / "proton" / "crypto",
            env={**os.environ, "VM_RECORD_FIXTURE": str(self.root)},
            check=True,
            timeout=120,
        )

    def test_contact_write_requires_owner_approval(self):
        self.start_owner()
        self.start_dav(scope="contacts-delete")
        _, headers, _ = self.request(CONTACT)
        self.assertEqual(
            self.request(CONTACT, "DELETE", **{"If-Match": headers["ETag"]})[0], 400
        )

    def test_signed_contact_write_roundtrip(self):
        self.encrypted_records()

        def save(name, data):
            path = self.root / (name + ".json")
            path.write_text(json.dumps(data))
            path.chmod(0o600)

        cfg = json.loads((self.root / "policy.json").read_bytes())
        save("policy", dict(cfg, contact_write=True, contact_delete=True))
        save("contacts", {"Code": 1000, "Total": 0, "Contacts": []})
        response = {"Code": 1000, "Contact": {"ID": "c1"}}
        save("contact_create", {"Code": 1001, "Responses": [{"Response": response}]})
        save("contact_update", response)
        save(
            "contact_delete",
            {"Code": 1001, "Responses": [{"ID": "c1", "Response": {"Code": 1000}}]},
        )
        self.env["VM_CONTACT_CAPTURE"] = "1"
        self.start_owner()
        self.start_dav(scope="contacts-delete")
        card = b"BEGIN:VCARD\r\nVERSION:4.0\r\nUID:c1\r\nFN:Sample\r\nNOTE:private value\r\nEND:VCARD\r\n"
        self.assertEqual(
            self.request(CONTACT, "PUT", card, **{"If-None-Match": "*"})[0], 201
        )
        create = json.loads((self.root / "contact_create.request").read_bytes())
        self.assertEqual(create["Overwrite"], 0)
        cards = create["Contacts"][0]["Cards"]
        self.assertEqual([part["Type"] for part in cards], [2, 3])
        self.assertTrue(
            all("BEGIN PGP SIGNATURE" in part["Signature"] for part in cards)
        )
        self.assertNotIn("private value", json.dumps(create))
        self.assertIn("BEGIN PGP MESSAGE", cards[1]["Data"])
        # Feed the actual encrypted request back through the native read path.
        save("contacts", {"Code": 1000, "Total": 1, "Contacts": [{"ID": "c1"}]})
        save("contact", {"Code": 1000, "Contact": {"ID": "c1", "Cards": cards}})
        status, headers, body = self.request(CONTACT)
        self.assertEqual((status, body), (200, card))
        guard = {"If-Match": headers["ETag"]}
        new = card.replace(b"Sample", b"Updated")
        tampered = [dict(cards[0], Signature=cards[1]["Signature"]), cards[1]]
        save("contact", {"Code": 1000, "Contact": {"ID": "c1", "Cards": tampered}})
        self.assertEqual(self.request(CONTACT, "PUT", new, **guard)[0], 400)
        self.assertFalse((self.root / "contact_update.request").exists())
        save("contact", {"Code": 1000, "Contact": {"ID": "c1", "Cards": cards}})
        self.assertEqual(self.request(CONTACT, "PUT", new, **guard)[0], 204)
        update = json.loads((self.root / "contact_update.request").read_bytes())
        save("contact", {"Code": 1000, "Contact": {"ID": "c1", **update}})
        self.assertEqual(self.request(CONTACT, "DELETE", **guard)[0], 412)
        status, headers, body = self.request(CONTACT)
        self.assertEqual((status, body), (200, new))
        self.assertEqual(
            self.request(CONTACT, "DELETE", **{"If-Match": headers["ETag"]})[0], 204
        )
        self.assertEqual(
            json.loads((self.root / "contact_delete.request").read_bytes()),
            {"IDs": ["c1"]},
        )

    def test_encrypted_records(self):
        self.encrypted_records()
        self.start_owner()
        self.start_dav()
        for path, marker in [
            (CONTACT, b"EMAIL:demo@example.invalid"),
            (EVENT, b"SUMMARY:Fixture meeting"),
        ]:
            status, _, data = self.request(path)
            self.assertEqual(status, 200)
            self.assertIn(marker, data)
            self.assertNotIn(b"PRIVATE KEY", data)

    def test_invalid_calendar_key_signature(self):
        self.encrypted_records()
        path = self.root / "bootstrap.json"
        obj = json.loads(path.read_bytes())
        obj["Passphrase"]["MemberPassphrases"][0]["Signature"] = "invalid"
        path.write_text(json.dumps(obj))
        self.start_owner()
        self.start_dav()
        self.assertEqual(self.request(EVENT)[0], 503)
        self.assertEqual(self.request(CONTACT)[0], 200)

    def test_account_and_calendar(self):
        self.env = prepare(self.root, expired=True)
        self.start_owner()
        self.start_dav()
        for path, uid in [(CONTACT, b"UID:c1"), (EVENT, b"UID:e1")]:
            folder = path.rsplit("/", 1)[0] + "/"
            code, _, xml = self.request(folder, "PROPFIND")
            self.assertEqual(code, 207)
            self.assertIn(
                path,
                [
                    e.text
                    for e in ET.fromstring(xml).findall("{DAV:}response/{DAV:}href")
                ],
            )
            code, headers, data = self.request(path)
            self.assertEqual(code, 200)
            self.assertIn(uid, data)
            self.assertEqual(headers["ETag"], '"' + digest(data.decode()) + '"')
            self.assertEqual(self.request(path, "DELETE")[0], 403)

    def test_fail_closed_on_wrong_identity(self):
        self.start_owner()
        self.start_dav(account=digest("other"))
        for path in (CONTACT, EVENT):
            code, _, body = self.request(path)
            self.assertEqual((code, body), (503, b""))

    def test_rejects_wrong_calendar(self):
        self.start_owner()
        self.start_dav(calendar=digest("other"))
        self.assertEqual(self.request(EVENT)[0], 503)
        self.assertEqual(self.request(CONTACT)[0], 200)

    def test_refresh_failure_cannot_serve_stale_records(self):
        owner = self.start_owner()
        self.start_dav()
        self.assertEqual(self.request(CONTACT)[0], 200)
        (self.root / "contact.json.status").write_text("401")
        (self.root / "refresh.json.status").write_text("403")
        self.assertEqual(self.request(CONTACT)[::2], (503, b""))
        self.assertNotEqual(owner.wait(timeout=5), 0)
        self.assertEqual(self.request(CONTACT)[::2], (503, b""))

    def sync(self, token=""):
        xml = (
            '<sync-collection xmlns="DAV:">'
            f"<sync-token>{token}</sync-token><sync-level>1</sync-level>"
            "<prop><getetag/></prop></sync-collection>"
        )
        code, _, body = self.request("/vulti/contacts/", "REPORT", xml.encode())
        self.assertEqual(code, 207)
        doc = ET.fromstring(body)
        self.assertEqual(doc.findtext("{DAV:}response/{DAV:}href"), CONTACT)
        return doc.findtext("{DAV:}sync-token"), doc.findtext(
            "{DAV:}response/{DAV:}status"
        )

    def test_decrypted_parts_keep_one_identity(self):
        self.start_owner()
        self.start_dav()
        for fixture, key, group, path, part, expected in [
            (
                "contact",
                "Contact",
                "Cards",
                CONTACT,
                "BEGIN:VCARD\r\nUID:c1\r\nTEL:+001 020\r\nEND:VCARD\r\n",
                b"TEL:+001 020",
            ),
            (
                "event",
                "Event",
                "SharedEvents",
                EVENT,
                "BEGIN:VEVENT\r\nUID:e1\r\nLOCATION:Office\r\nEND:VEVENT\r\n",
                b"LOCATION:Office",
            ),
        ]:
            file = self.root / (fixture + ".json")
            payload = json.loads(file.read_text())
            row = {"Type": 0, "Data": part}
            payload[key][group].append(row)
            file.write_text(json.dumps(payload))
            code, _, data = self.request(path)
            self.assertEqual(code, 200)
            self.assertIn(expected, data)
            self.assertEqual(data.count(b"UID:"), 1)
            row["Data"] = part.replace("UID:", "UID:other")
            file.write_text(json.dumps(payload))
            self.assertEqual(self.request(path)[::2], (503, b""))

    def test_contact_changes_and_tombstones(self):
        self.start_owner()
        self.start_dav()
        initial, _ = self.sync()
        code, before, _ = self.request(CONTACT)
        self.assertEqual(code, 200)
        item = self.root / "contact.json"
        payload = json.loads(item.read_text())
        card = payload["Contact"]["Cards"][0]
        card["Data"] = card["Data"].replace("Zoë & Mei", "Updated")
        item.write_text(json.dumps(payload))
        code, after, body = self.request(CONTACT)
        self.assertEqual(code, 200)
        self.assertNotEqual(before["ETag"], after["ETag"])
        self.assertIn(b"FN:Updated", body)
        updated, _ = self.sync(initial)
        self.assertNotEqual(updated, initial)
        (self.root / "contacts.json").write_text(
            '{"Code":1000,"Contacts":[],"Total":0}'
        )
        self.assertEqual(self.request(CONTACT)[0], 404)
        _, deleted = self.sync(updated)
        self.assertIn("404", deleted)

    def test_encrypted_contact_cache_requires_fresh_validated_source(self):
        self.encrypted_records()
        self.start_owner()
        self.start_dav()
        # Exercise both an initial decrypt and the repeated request path.
        for _ in range(2):
            status, _, data = self.request(CONTACT)
            self.assertEqual(status, 200)
            self.assertIn(b"EMAIL:demo@example.invalid", data)
        card = self.root / "contact.json"
        original = card.read_bytes()
        record = json.loads(original)
        record["Contact"]["Cards"][0]["Data"] = "invalid"
        card.write_text(json.dumps(record))
        self.assertEqual(self.request(CONTACT)[::2], (503, b""))
        card.write_bytes(original)
        self.assertEqual(self.request(CONTACT)[0], 200)
        index = self.root / "contacts.json"
        listing = json.loads(index.read_bytes())
        listing["Contacts"] *= 2
        listing["Total"] = 2
        index.write_text(json.dumps(listing))
        self.assertEqual(self.request(CONTACT)[::2], (503, b""))
        config = self.root / "config.json"
        policy = json.loads(config.read_bytes())
        policy["devices"] = []
        config.write_text(json.dumps(policy))
        self.assertEqual(self.request(CONTACT)[::2], (401, b""))

    def test_prior_week_series_and_excluded_occurrence(self):
        self.start_owner()
        self.start_dav()
        index = self.root / "events.json"
        listing = json.loads(index.read_bytes())
        first = listing["Events"][0]
        first["StartTime"] -= 7 * 86400
        first["EndTime"] -= 7 * 86400
        first["RRule"] = "FREQ=WEEKLY;COUNT=2"
        index.write_text(json.dumps(listing))
        path = self.root / "event.json"
        record = json.loads(path.read_bytes())
        part = record["Event"]["SharedEvents"][0]
        part["Data"] = (
            part["Data"]
            .replace("20261224", "20261217")
            .replace("END:VEVENT", "RRULE:FREQ=WEEKLY;COUNT=2\r\nEND:VEVENT")
        )
        path.write_text(json.dumps(record))
        status, _, body = self.request(EVENT)
        self.assertEqual(status, 200)
        self.assertIn(b"RRULE:FREQ=WEEKLY;COUNT=2", body)
        part["Data"] = part["Data"].replace(
            "END:VEVENT", "EXDATE:20261224T100000Z\r\nEND:VEVENT"
        )
        path.write_text(json.dumps(record))
        self.assertEqual(self.request(EVENT)[0], 404)
