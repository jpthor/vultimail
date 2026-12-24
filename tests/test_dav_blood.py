"""Offline HTTP contract for the synthetic Blood DAV process."""

import base64
import hashlib
import http.client
import os
import selectors
import socket
import sqlite3
import subprocess
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

BINARY = os.environ.get("VULTIDAV_BLOOD_BIN")
DAV = "{DAV:}"
HOME = "/vulti/"
CONTACTS = HOME + "contacts/"
CALENDAR = HOME + "default/"
CARD = CONTACTS + "c1.vcf"
EVENT = CALENDAR + "e1.ics"
PROPERTIES = """<?xml version="1.0"?>
<d:propfind xmlns:d="DAV:">
  <d:prop><d:displayname/><d:resourcetype/><d:getetag/></d:prop>
</d:propfind>"""


def report(collection, *hrefs):
    if collection == CONTACTS:
        family, data, ns = "addressbook", "address-data", "carddav"
        predicate = "<X:filter/>"
    else:
        family, data, ns = "calendar", "calendar-data", "caldav"
        predicate = '<X:filter><X:comp-filter name="VCALENDAR"><X:comp-filter name="VEVENT"/></X:comp-filter></X:filter>'
    if hrefs:
        predicate = "".join(f"<D:href>{href}</D:href>" for href in hrefs)
    name = family + ("-multiget" if hrefs else "-query")
    return (
        f'<X:{name} xmlns:D="DAV:" xmlns:X="urn:ietf:params:xml:ns:{ns}">'
        f"<D:prop><D:getetag/><X:{data}/></D:prop>{predicate}</X:{name}>"
    )


def rows(payload):
    tree = ET.fromstring(payload)
    return {x.findtext(DAV + "href"): x for x in tree.findall(DAV + "response")}


def properties(payload):
    return {
        href: (
            row.findtext(".//" + DAV + "displayname"),
            {e.tag for e in row.find(".//" + DAV + "resourcetype")},
        )
        for href, row in rows(payload).items()
        if href in (CONTACTS, CALENDAR)
    }


@unittest.skipUnless(BINARY, "Set VULTIDAV_BLOOD_BIN to the compiled pilot path")
class BloodDAV(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.binary = str(Path(BINARY).resolve(strict=True))
        proc = subprocess.Popen(
            [cls.binary],
            env={"VULTIDAV_SYNTHETIC": "1"},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
        )
        cls.addClassCleanup(proc.stdout.close)
        cls.addClassCleanup(proc.wait, timeout=5)
        cls.addClassCleanup(proc.terminate)
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            if not selector.select(timeout=10):
                raise RuntimeError("No port announcement")
            cls.port = int(proc.stdout.readline())

    def request(self, path, method="PROPFIND", *, scope="all", body="", **headers):
        if scope:
            token = base64.b64encode(f"vulti:fixture-{scope}".encode()).decode()
            headers["Authorization"] = "Basic " + token
        client = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            client.request(method, path, body=body.encode(), headers=headers)
            result = client.getresponse()
            return result.status, result.headers, result.read()
        finally:
            client.close()

    def test_explicit_fixture_mode(self):
        self.assertEqual(
            subprocess.run([self.binary], check=False, env={}, timeout=3).returncode, 2
        )

    def test_authentication_and_discovery(self):
        for scope in (None, "invalid"):
            code, headers, data = self.request("/", scope=scope)
            self.assertEqual(code, 401)
            self.assertIn("Basic", headers["WWW-Authenticate"])
            self.assertEqual(data, b"")
        for kind in ("carddav", "caldav"):
            code, headers, _ = self.request("/.well-known/" + kind)
            self.assertEqual((code, headers["Location"]), (308, "/"))
        code, headers, _ = self.request("/", "OPTIONS")
        self.assertEqual(code, 200)
        self.assertIn("PROPFIND", headers["Allow"])
        self.assertNotIn("PUT", headers["Allow"])
        code, _, tree = self.request("/", Depth="0")
        self.assertEqual(code, 207)
        self.assertEqual(
            ET.fromstring(tree).findtext(".//{DAV:}current-user-principal/{DAV:}href"),
            HOME,
        )

    def test_scope_and_depth(self):
        for scope, allowed, denied, hidden in [
            ("calendar", CALENDAR, CONTACTS, CARD),
            ("contacts", CONTACTS, CALENDAR, EVENT),
        ]:
            self.assertEqual(
                set(rows(self.request(HOME, scope=scope, Depth="1")[2])),
                {HOME, allowed},
            )
            for method in ("GET", "HEAD", "PROPFIND"):
                for path in (denied, hidden):
                    self.assertEqual(self.request(path, method, scope=scope)[0], 403)
        self.assertEqual(set(rows(self.request(HOME, Depth="0")[2])), {HOME})
        self.assertEqual(self.request(HOME, Depth="infinity")[0], 403)

    def test_selected_properties_and_namespace_isolation(self):
        body = """<propfind xmlns="DAV:" xmlns:z="urn:example:unknown">
        <prop><displayname/><z:displayname/></prop></propfind>"""
        code, _, xml = self.request(CONTACTS, Depth="1", body=body)
        self.assertEqual(code, 207)
        card = rows(xml)[CARD]
        self.assertEqual(card.findtext(".//{DAV:}displayname"), "Zoë & Mei")
        self.assertIsNone(card.find(".//{DAV:}getetag"))
        missing = card.findall("{DAV:}propstat")[1]
        self.assertIn("404", missing.findtext("{DAV:}status"))
        self.assertIsNotNone(missing.find(".//{urn:example:unknown}displayname"))

    def test_resources_and_conditional_reads(self):
        for path, info, mime in [
            (CARD, "VCARD", "text/vcard"),
            (EVENT, "VCALENDAR", "text/calendar"),
        ]:
            status, headers, data = self.request(path, "GET")
            self.assertEqual(status, 200)
            self.assertTrue(headers["Content-Type"].startswith(mime))
            self.assertTrue(data.startswith(f"BEGIN:{info}\r\n".encode()))
            self.assertTrue(data.endswith(f"END:{info}\r\n".encode()))
            self.assertEqual(int(headers["Content-Length"]), len(data))
            _, _, xml = self.request(path, body=PROPERTIES)
            self.assertEqual(
                rows(xml)[path].findtext(".//{DAV:}getetag"), headers["ETag"]
            )
            status, head, empty = self.request(path, "HEAD")
            self.assertEqual(
                (status, head["Content-Length"], empty), (200, str(len(data)), b"")
            )
            status, _, data = self.request(
                path, "GET", **{"If-None-Match": headers["ETag"]}
            )
            self.assertEqual((status, data), (304, b""))

    def test_unsafe_and_unsupported_requests(self):
        for method in ("PUT", "DELETE", "MOVE", "MKCOL", "REPORT", "PROPPATCH"):
            self.assertEqual(self.request(CARD, method, body="x")[0], 403)
        for path in ("/vulti/../", "/vulti/%2e%2e/", "/vulti/default/unknown.ics"):
            self.assertEqual(self.request(path, "GET")[0], 404)
        for body in ("<bad>", "<!DOCTYPE propfind>", "<d:propfind/>", "<x>\x00</x>"):
            self.assertEqual(self.request("/", body=body)[0], 400)
        self.assertEqual(self.request(CARD, "GET")[0], 200)

    def test_split_frame_and_duplicate_headers(self):
        for suffix, expected in [
            (b"Content-Length: 0\r\ncontent-length: 0", 400),
            (b"Transfer-Encoding: chunked", 400),
            (b"Content-Length: 65537", 413),
            (b"Content-Length: 0", 401),
        ]:
            with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
                sock.sendall(
                    b"PROPFIND / HTTP/1.1\r\nHost: localhost\r\n" + suffix + b"\r\n\r"
                )
                sock.sendall(b"\n")
                result = http.client.HTTPResponse(sock)
                result.begin()
                self.assertEqual(result.status, expected)
                result.read()

    def test_reports_return_only_requested_items(self):
        for home, href, key, expected in (
            (
                CONTACTS,
                CARD,
                "{urn:ietf:params:xml:ns:carddav}address-data",
                "FN:Zoë & Mei",
            ),
            (
                CALENDAR,
                EVENT,
                "{urn:ietf:params:xml:ns:caldav}calendar-data",
                "SUMMARY:Fixture meeting",
            ),
        ):
            with self.subTest(home=home):
                missing = home + "missing.ics"
                scope = "contacts" if home == CONTACTS else "calendar"
                for hrefs in ([], [href, missing]):
                    code, _, xml = self.request(
                        home,
                        "REPORT",
                        scope=scope,
                        Depth="1",
                        body=report(home, *hrefs),
                    )
                    self.assertEqual(code, 207)
                    items = rows(xml)
                    self.assertEqual(set(items), set(hrefs or [href]))
                    self.assertIn(expected, items[href].findtext(".//" + key))
                    self.assertEqual(
                        items[href].findtext(".//{DAV:}getetag"),
                        self.request(href, "GET")[1]["ETag"],
                    )
                    if hrefs:
                        self.assertIn("404", items[missing].findtext("{DAV:}status"))

    def test_report_scope_and_predicates(self):
        for scope, home in (("contacts", CALENDAR), ("calendar", CONTACTS)):
            self.assertEqual(
                self.request(home, "REPORT", scope=scope, body=report(home))[0], 403
            )
        for href in (
            EVENT,
            CONTACTS + "../default/e1.ics",
            CONTACTS + "%2e%2e/default/e1.ics",
            "https://fixture.invalid/vulti/contacts/c1.vcf",
        ):
            code, _, data = self.request(
                CONTACTS, "REPORT", body=report(CONTACTS, CARD, href)
            )
            self.assertEqual((code, data), (403, b""))
        self.assertEqual(
            self.request(CALENDAR, "REPORT", body=report(CONTACTS))[0], 403
        )
        filtered = report(CALENDAR).replace("VEVENT", "VTODO")
        self.assertEqual(self.request(CALENDAR, "REPORT", body=filtered)[0], 400)
        self.assertEqual(self.request(CALENDAR, body=report(CALENDAR))[0], 400)
        self.assertEqual(
            self.request(CALENDAR, "REPORT", body=report(CALENDAR, *([EVENT] * 65)))[0],
            400,
        )

    def reference(self):
        try:
            import httpx

            import vultimail_dav as dav
        except ModuleNotFoundError as exc:
            if exc.name in ("radicale", "waitress", "httpx"):
                self.skipTest("Install optional Python DAV dependencies to compare")
            raise

        # Exact same synthetic resources on either side. No live MCP bridge.
        data = {
            "contact-1": self.request(CARD, "GET")[2].decode(),
            "event-1": self.request(EVENT, "GET")[2].decode(),
        }

        def fake(name, **kwargs):
            if name == "list_contact_records":
                return {
                    "items": [{"contact_id": "contact-1"}],
                    "total": 1,
                    "more": False,
                }
            if name == "list_events":
                return {"items": [{"event_id": "event-1"}], "more": False}
            if name in ("read_contact", "read_event"):
                path = kwargs["path"]
                return {
                    "content": data[path],
                    "path": path,
                    "etag": dav.digest(data[path]),
                }
            raise AssertionError(name)

        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        devices = SimpleNamespace(managed=False, match=lambda secret, user: True)
        app = dav.application(fake, db, ["default"], devices, False, background=False)
        return httpx.Client(
            transport=httpx.WSGITransport(app=app),
            auth=("vulti", "p" * 43),
            base_url="https://fixture.invalid",
        )

    def test_compare_python_discovery(self):
        with self.reference() as reference:
            result = reference.request(
                "PROPFIND",
                HOME,
                headers={"Depth": "1", "Content-Type": "application/xml"},
                content=PROPERTIES,
            )
        code, _, body = self.request(HOME, Depth="1", body=PROPERTIES)
        self.assertEqual((result.status_code, code), (207, 207))
        self.assertEqual(set(properties(body)), {CONTACTS, CALENDAR})
        self.assertEqual(properties(result.content), properties(body))

    def test_compare_python_reports(self):
        with self.reference() as reference:
            for home, data_name, uid in (
                (CALENDAR, "{urn:ietf:params:xml:ns:caldav}calendar-data", "UID:e1"),
                (CONTACTS, "{urn:ietf:params:xml:ns:carddav}address-data", "UID:c1"),
            ):
                # Python derives resource paths from UID digests. Discover each
                # implementation's href and replay it in that side's multiget.
                old_hrefs, new_hrefs = [], []
                for operation in ("query", "multiget"):
                    with self.subTest(home=home, operation=operation):
                        response = reference.request(
                            "REPORT",
                            home,
                            headers={"Depth": "1", "Content-Type": "application/xml"},
                            content=report(home, *old_hrefs),
                        )
                        code, _, xml = self.request(
                            home, "REPORT", Depth="1", body=report(home, *new_hrefs)
                        )
                        self.assertEqual((response.status_code, code), (207, 207))
                        old = rows(response.content)
                        new = rows(xml)
                        self.assertEqual((len(old), len(new)), (1, 1))
                        for item in (
                            next(iter(old.values())),
                            next(iter(new.values())),
                        ):
                            self.assertIn(uid, item.findtext(".//" + data_name))
                            self.assertTrue(item.findtext(".//{DAV:}getetag"))
                        old_hrefs, new_hrefs = list(old), list(new)

    def sync(self, parent, token="", scope="all", level="1"):
        body = f"""<sync-collection xmlns="DAV:">
        <sync-token>{token}</sync-token><sync-level>{level}</sync-level>
        <prop><getetag/></prop></sync-collection>"""
        return self.request(parent, "REPORT", body=body, scope=scope, Depth="1")

    def delta(self, parent, token=""):
        status, _, result = self.sync(parent, token)
        self.assertEqual(status, 207)
        return ET.fromstring(result).findtext(DAV + "sync-token"), rows(result)

    def test_sync_scope_and_validation(self):
        before, items = self.delta(CONTACTS)
        self.assertEqual(set(items), {CARD})
        self.assertEqual(self.delta(CONTACTS, before), (before, {}))
        self.assertEqual(self.sync(CONTACTS, scope="calendar")[0], 403)
        self.assertEqual(self.sync(CALENDAR, before)[0], 403)
        code, _, xml = self.sync(CONTACTS, "https://fixture.invalid/expired")
        self.assertEqual(code, 403)
        self.assertIsNotNone(ET.fromstring(xml).find(DAV + "valid-sync-token"))
        self.assertEqual(self.sync(CONTACTS, level="infinity")[0], 400)
        prop = '<propfind xmlns="DAV:"><prop><sync-token/><supported-report-set/></prop></propfind>'
        code, _, xml = self.request(CONTACTS, body=prop)
        self.assertEqual(code, 207)
        props = ET.fromstring(xml)
        self.assertEqual(props.findtext(".//{DAV:}sync-token"), before)
        self.assertIsNotNone(props.find(".//{DAV:}sync-collection"))
        empty = '<sync-collection xmlns="DAV:"><sync-token/><sync-level>1</sync-level><prop><getetag/></prop></sync-collection>'
        self.assertEqual(self.request(CONTACTS, "REPORT", body=empty)[0], 207)
        bad = empty.replace("<sync-token/>", "<sync-token/><sync-token/>")
        self.assertEqual(self.request(CONTACTS, "REPORT", body=bad)[0], 400)

    def test_conditional_updates_and_sync(self):
        for collection, leaf, scope, old, title, kind in [
            (CONTACTS, "new.vcf", "write-contacts", CARD, "Zoë & Mei", "text/vcard"),
            (
                CALENDAR,
                "new.ics",
                "write-calendar",
                EVENT,
                "Fixture meeting",
                "text/calendar",
            ),
        ]:
            with self.subTest(collection=collection):
                initial, _ = self.delta(collection)
                path = collection + leaf
                payload = self.request(old, "GET")[2].decode()
                payload = payload.replace("UID:c1", "UID:next").replace(
                    "UID:e1", "UID:next"
                )
                payload = payload.replace(
                    "EMAIL:", "TEL;TYPE=cell:+1 (234) 567 8900 ext. 2\r\nEMAIL:"
                )
                create = {
                    "If-None-Match": "*",
                    "Content-Type": kind + "; charset=UTF-8",
                }
                code, headers, _ = self.request(
                    path, "PUT", body=payload, scope=scope, **create
                )
                self.assertEqual(code, 201)
                first = headers["ETag"]
                self.assertEqual(self.request(path, "GET")[2], payload.encode())
                self.assertEqual(
                    self.request(path, "PUT", body=payload, scope=scope, **create)[0],
                    412,
                )
                token, changes = self.delta(collection, initial)
                self.assertNotEqual(token, initial)
                self.assertEqual(set(changes), {path})
                self.assertEqual(changes[path].findtext(".//{DAV:}getetag"), first)
                match = {"If-Match": first}
                self.assertEqual(
                    self.request(path, "PUT", scope=scope, body=payload, **match)[0],
                    204,
                )
                self.assertEqual(self.delta(collection, token), (token, {}))
                revised = payload.replace(title, "Revised & Renamed")
                code, hdr, _ = self.request(
                    path, "PUT", scope=scope, body=revised, **match
                )
                self.assertEqual(code, 204)
                second = hdr["ETag"]
                self.assertNotEqual(first, second)
                for method in ("PUT", "DELETE", "GET"):
                    self.assertEqual(
                        self.request(path, method, scope=scope, **match)[0], 412
                    )
                self.assertEqual(self.request(path, "GET")[2], revised.encode())
                latest, changes = self.delta(collection, token)
                self.assertEqual(changes[path].findtext(".//{DAV:}getetag"), second)
                self.assertEqual(
                    self.request(path, "DELETE", scope=scope, **{"If-Match": second})[
                        0
                    ],
                    204,
                )
                self.assertEqual(self.request(path, "GET")[0], 404)
                current, changes = self.delta(collection, latest)
                self.assertNotEqual(current, latest)
                self.assertIn("404", changes[path].findtext(DAV + "status"))
                self.assertEqual(self.delta(collection, initial), (current, {}))

    def test_write_guards_and_duplicate_uids(self):
        code, hdr, raw = self.request(CARD, "GET")
        self.assertEqual(code, 200)
        body = raw.decode()
        write = "write-contacts"
        match = {"If-Match": hdr["ETag"]}
        create = {"If-None-Match": "*"}
        token, _ = self.delta(CONTACTS)
        for scope in ("contacts", "all", "write-calendar"):
            self.assertEqual(self.request(CARD, "DELETE", scope=scope, **match)[0], 403)
        for path in (CONTACTS, CONTACTS + "../tmp.vcf", CONTACTS + "x.ics", HOME):
            self.assertEqual(
                self.request(path, "PUT", scope=write, body=body, **create)[0], 403
            )
        self.assertEqual(self.request(CARD, "DELETE", scope=write)[0], 428)
        self.assertEqual(
            self.request(CARD, "DELETE", scope=write, **{"If-Match": "*"})[0], 412
        )
        self.assertEqual(
            self.request(CARD, "DELETE", scope=write, **match, **create)[0], 400
        )
        duplicate = CONTACTS + "other.vcf"
        self.assertEqual(
            self.request(duplicate, "PUT", scope=write, body=body, **create)[0], 409
        )
        self.assertEqual(
            self.request(
                CARD,
                "PUT",
                scope=write,
                body=body.replace("UID:c1", "UID:new"),
                **match,
            )[0],
            409,
        )
        for invalid in [
            body.replace("FN:", "N:"),
            body.replace("UID:", "UID:dupe\r\nUID:"),
            body + body,
        ]:
            self.assertEqual(
                self.request(CARD, "PUT", scope=write, body=invalid, **match)[0], 400
            )
        self.assertEqual(self.request(CARD, "GET")[2], raw)
        self.assertEqual(self.delta(CONTACTS, token), (token, {}))

    def test_journal_retention_and_collection_isolation(self):
        token, _ = self.delta(CONTACTS)
        unchanged, _ = self.delta(CALENDAR)
        path = CONTACTS + "history.vcf"
        guard = {"If-None-Match": "*"}
        for n in range(33):
            payload = f"BEGIN:VCARD\r\nVERSION:4.0\r\nUID:journal\r\nFN:Entry {n}\r\nEND:VCARD\r\n"
            code, headers, _ = self.request(
                path, "PUT", scope="write", body=payload, **guard
            )
            self.assertEqual(code, 201 if n == 0 else 204)
            guard = {"If-Match": headers["ETag"]}
            if n == 31:
                self.assertEqual(set(self.delta(CONTACTS, token)[1]), {path})
        self.assertEqual(self.sync(CONTACTS, token)[0], 403)
        self.assertEqual(self.delta(CALENDAR, unchanged), (unchanged, {}))
        self.assertEqual(self.request(path, "DELETE", scope="write", **guard)[0], 204)

    def test_calendar_range_against_radicale(self):
        query = report(CALENDAR)
        with self.reference() as reference:
            for params, count in (
                ('start="20261224T100000Z" end="20261224T110000Z"', 1),
                ('start="20261224T105959Z"', 1),
                ('end="20261224T100001Z"', 1),
                ('end="20261224T100000Z"', 0),
                ('start="20261224T110000Z"', 0),
            ):
                with self.subTest(params=params):
                    body = query.replace(
                        'name="VEVENT"/>',
                        f'name="VEVENT"><X:time-range {params}/></X:comp-filter>',
                    )
                    expected = reference.request(
                        "REPORT",
                        CALENDAR,
                        headers={"Depth": "1", "Content-Type": "application/xml"},
                        content=body,
                    )
                    code, _, xml = self.request(
                        CALENDAR, "REPORT", Depth="1", body=body
                    )
                    self.assertEqual((code, expected.status_code), (207, 207))
                    self.assertEqual(len(rows(expected.content)), count)
                    self.assertEqual(len(rows(xml)), count)

    def test_unsupported_calendar_predicates_fail_closed(self):
        query = report(CALENDAR)
        for params in (
            "",
            'start="20260229T120000Z"',
            'start="20261224T120000Z" end="20261224T110000Z"',
            'end="20261224T180000"',
        ):
            body = query.replace(
                'name="VEVENT"/>',
                f'name="VEVENT"><X:time-range {params}/></X:comp-filter>',
            )
            self.assertEqual(self.request(CALENDAR, "REPORT", body=body)[0], 400)

    def test_owner_snapshot_rejects_untrusted_paths(self):
        for path in ("", "relative", "/tmp", "/tmp/vultidav-abcdef/../x"):
            with self.subTest(path=path):
                result = subprocess.run(
                    [self.binary],
                    check=False,
                    timeout=3,
                    env={"VULTIDAV_SYNTHETIC": "1", "VULTIDAV_OWNER_FIXTURE_DIR": path},
                )
                self.assertEqual(result.returncode, 3)

    @unittest.skipUnless(
        os.getenv("VULTIMAIL_OWNER_BIN"),
        "Set VULTIMAIL_OWNER_BIN to the synthetic Blood owner",
    )
    def test_native_owner_snapshot(self):
        for scope in ("metadata", "full"):
            directory = tempfile.TemporaryDirectory(dir="/tmp", prefix="vultidav-")
            self.addCleanup(directory.cleanup)
            owner = subprocess.Popen(
                [os.environ["VULTIMAIL_OWNER_BIN"]],
                env={
                    "VULTIMAIL_OWNER_FIXTURE_DIR": directory.name,
                    "VULTIMAIL_OWNER_FIXTURE_SCOPE": scope,
                },
            )
            self.addCleanup(owner.wait, timeout=5)
            self.addCleanup(owner.terminate)
            deadline = time.monotonic() + 5
            while not (Path(directory.name) / "socket").exists():
                self.assertIsNone(owner.poll())
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)
            candidate = subprocess.Popen(
                [self.binary],
                env={
                    "VULTIDAV_SYNTHETIC": "1",
                    "VULTIDAV_OWNER_FIXTURE_DIR": directory.name,
                },
                stdout=subprocess.PIPE,
            )
            self.addCleanup(candidate.stdout.close)
            self.addCleanup(candidate.wait, timeout=5)
            self.addCleanup(candidate.terminate)
            if scope == "metadata":
                self.assertEqual(candidate.wait(timeout=5), 3)
                continue
            with selectors.DefaultSelector() as selector:
                selector.register(candidate.stdout, selectors.EVENT_READ)
                self.assertTrue(selector.select(timeout=5))
                self.port = int(candidate.stdout.readline())
            for path in (CARD, EVENT):
                status, hdr, raw = self.request(path, "GET")
                self.assertEqual(status, 200)
                self.assertEqual(
                    hdr["ETag"], '"' + hashlib.sha256(raw).hexdigest() + '"'
                )
                code, _, _ = self.request(
                    path, "DELETE", scope="write", **{"If-Match": hdr["ETag"]}
                )
                self.assertEqual(code, 403)
                self.assertNotIn(
                    "PUT", self.request(path, "OPTIONS", scope="write")[1]["Allow"]
                )

    def configured(self, fixed_port=None, rpc=None):
        import json
        import secrets

        directory = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        addr = root / "socket"
        if rpc is None:
            owner = subprocess.Popen(
                [os.environ["VULTIMAIL_OWNER_BIN"]],
                env={
                    "VULTIMAIL_OWNER_FIXTURE_DIR": directory.name,
                    "VULTIMAIL_OWNER_FIXTURE_SCOPE": "full",
                },
            )
            self.addCleanup(owner.wait, timeout=5)
            self.addCleanup(owner.terminate)
            deadline = time.monotonic() + 5
            while not addr.is_socket():
                self.assertIsNone(owner.poll())
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)
        else:
            import socketserver
            import threading

            class Handler(socketserver.StreamRequestHandler):
                def handle(self):
                    token, op, args = json.loads(self.rfile.readline())
                    if token != "a" * 64:
                        return
                    result = rpc(op, args)
                    if result is not None:
                        self.wfile.write(json.dumps(result).encode() + b"\n")

            owner = socketserver.UnixStreamServer(str(addr), Handler)
            thread = threading.Thread(
                target=owner.serve_forever, args=(0.02,), daemon=True
            )
            thread.start()
            self.addCleanup(owner.server_close)
            self.addCleanup(thread.join, timeout=5)
            self.addCleanup(owner.shutdown)
        scope = secrets.token_urlsafe(32)
        token = base64.b64encode(f"vulti:fixture-{scope}".encode())
        device = {
            "scope": "all",
            "authorization_sha256": hashlib.sha256(b"Basic " + token).hexdigest(),
        }
        config = {
            "socket": str(addr),
            "uid": os.getuid(),
            "token": "a" * 64,
            "account_identity": hashlib.sha256(
                b'["account","fixture-owner"]'
            ).hexdigest(),
            "calendar_identity": hashlib.sha256(
                b'["calendar","fixture-owner","fixture-calendar"]'
            ).hexdigest(),
            "address": "fixture@example.invalid",
            "start": "20261224T000000Z",
            "end": "20261225T000000Z",
            "devices": [device],
        }

        def replace(**values):
            temp = root / "new"
            temp.write_text(json.dumps(config | values))
            temp.chmod(0o600)
            temp.replace(root / "config.json")

        replace()
        env = {"VULTIDAV_CONFIG_DIR": directory.name}
        if fixed_port is not None:
            env["VULTIDAV_PORT"] = str(fixed_port)
        child = subprocess.Popen(
            [self.binary],
            env=env,
            stdout=subprocess.PIPE,
        )
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.wait, timeout=5)
        self.addCleanup(child.terminate)
        with selectors.DefaultSelector() as selector:
            selector.register(child.stdout, selectors.EVENT_READ)
            self.assertTrue(selector.select(timeout=5))
            self.port = int(child.stdout.readline())
        return owner, scope, device, replace

    @unittest.skipUnless(
        os.environ.get("VULTIMAIL_OWNER_BIN"), "requires synthetic owner"
    )
    def test_configured_gateway(self):
        owner, scope, device, replace = self.configured()
        self.assertEqual(self.request(HOME, scope="all")[0], 401)
        self.assertEqual(self.request(HOME, scope="write")[0], 401)
        for parent, uid, suffix in ((CONTACTS, b"c1", "vcf"), (CALENDAR, b"e1", "ics")):
            leaf = parent + hashlib.sha256(uid).hexdigest() + "." + suffix
            result = self.request(parent, scope=scope, Depth="1")
            self.assertEqual(result[0], 207)
            self.assertEqual(set(rows(result[2])), {leaf, parent})
            code, headers, body = self.request(leaf, "GET", scope=scope)
            self.assertEqual(code, 200)
            self.assertIn(b"UID:" + uid, body)
            self.assertEqual(
                headers["ETag"], '"' + hashlib.sha256(body).hexdigest() + '"'
            )
            self.assertEqual(self.request(leaf, "DELETE", scope=scope)[0], 403)
            self.assertEqual(self.request(leaf, "PUT", scope=scope)[0], 403)
            code, _, xml = self.sync(parent, scope=scope)
            self.assertEqual(code, 207)
            token = ET.fromstring(xml).findtext(DAV + "sync-token")
            self.assertEqual(set(rows(xml)), {leaf})
            self.assertEqual(rows(self.sync(parent, token, scope=scope)[2]), {})
        replace(devices=[device | {"scope": "contacts"}])
        self.assertEqual(self.request(CALENDAR, scope=scope)[0], 403)
        self.assertEqual(self.request(CONTACTS, scope=scope)[0], 207)
        replace(devices=[])
        self.assertEqual(self.request(CONTACTS, scope=scope)[0], 401)
        replace(devices=[device, device])
        self.assertEqual(self.request(CONTACTS, scope=scope)[0], 503)
        replace(account_identity="0" * 64)
        self.assertEqual(self.request(CONTACTS, scope=scope)[0], 403)
        replace()
        owner.terminate()
        owner.wait(timeout=5)
        self.assertEqual(self.request(CONTACTS, scope=scope)[0], 503)

    def test_configured_mode_isolation(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as directory:
            path = Path(directory) / "config.json"
            path.write_text("{}")
            path.chmod(0o644)
            env = {"VULTIDAV_CONFIG_DIR": directory}
            self.assertEqual(
                subprocess.run(
                    [self.binary], env=env, timeout=5, check=False
                ).returncode,
                3,
            )
            env["VULTIDAV_SYNTHETIC"] = "1"
            self.assertEqual(
                subprocess.run(
                    [self.binary], env=env, timeout=5, check=False
                ).returncode,
                2,
            )

    @unittest.skipUnless(
        os.environ.get("VULTIMAIL_OWNER_BIN"), "requires synthetic owner"
    )
    def test_fixed_loopback_port(self):
        with socket.socket(socket.AF_INET) as candidate:
            candidate.bind(("127.0.0.1", 0))
            port = candidate.getsockname()[1]
        _, scope, _, _ = self.configured(port)
        self.assertEqual(self.port, port)
        self.assertEqual(self.request(HOME, scope=scope)[0], 207)
        self.assertEqual(self.request(HOME, scope="all")[0], 401)

    def test_reject_invalid_port_before_listening(self):
        for bad in ("", "0", "0123", "65536", "127.0.0.1:5232"):
            env = {"VULTIDAV_CONFIG_DIR": "/invalid", "VULTIDAV_PORT": bad}
            self.assertEqual(
                subprocess.run(
                    [self.binary], env=env, timeout=4, check=False
                ).returncode,
                2,
            )
        self.assertEqual(
            subprocess.run(
                [self.binary],
                env={"VULTIDAV_SYNTHETIC": "1", "VULTIDAV_PORT": "5232"},
                timeout=4,
                check=False,
            ).returncode,
            2,
        )

    def test_configured_contact_writes(self):
        def digest(s):
            return hashlib.sha256(s.encode()).hexdigest()

        identity = digest('["account","fixture-owner"]')
        path = CONTACTS + digest("friend") + ".vcf"
        body = "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:friend\r\nFN:Old\r\nTEL:+001 020\r\nEND:VCARD\r\n"
        updated = body.replace("FN:Old", "FN:New")
        calls, cards = [], []
        revoke = False
        reply = {"accepted": True}

        def owner(op, args):
            if op == "contact_snapshot":
                if revoke:
                    replace(devices=[])
                return {"account_identity": identity, "cards": cards}
            calls.append((op, args))
            if reply and len(reply) == 1 and reply.get("accepted") is True:
                cards[:] = [args["content"]] if args["content"] else []
            return reply

        _, scope, device, replace = self.configured(rpc=owner)

        def grant(name):
            replace(devices=[device | {"scope": name}])

        def put(value, match="", href=path):
            guard = {"If-Match": match} if match else {"If-None-Match": "*"}
            return self.request(href, "PUT", body=value, scope=scope, **guard)[0]

        def delete(tag):
            return self.request(path, "DELETE", scope=scope, **{"If-Match": tag})[0]

        self.assertEqual(put(body), 403)
        grant("contacts-write")
        allow = self.request(CONTACTS, "OPTIONS", scope=scope)[1]["Allow"]
        self.assertIn("PUT", allow)
        self.assertNotIn("DELETE", allow)
        self.assertEqual(put(body, href=EVENT), 403)
        self.assertEqual(put(body, href=CARD), 409)
        self.assertEqual(put(body.replace("TEL:", "TEL;TYPE=cell:")), 400)
        self.assertEqual(self.request(path, "PUT", body=body, scope=scope)[0], 428)
        self.assertEqual(calls, [])
        self.assertEqual(put(body), 201)
        self.assertEqual(
            calls,
            [
                (
                    "write_contact",
                    {
                        "account_identity": identity,
                        "address": "fixture@example.invalid",
                        "uid": "friend",
                        "expected": "",
                        "content": body,
                    },
                )
            ],
        )
        self.assertEqual(put(body), 412)
        tag = self.request(path, "GET", scope=scope)[1]["ETag"]
        self.assertEqual(delete(tag), 403)
        self.assertEqual(put(updated, "*"), 412)
        self.assertEqual(put(updated.replace("UID:friend", "UID:other"), tag), 409)
        self.assertEqual(len(calls), 1)
        self.assertEqual(put(updated, tag), 204)
        self.assertEqual(calls[-1][1]["expected"], digest(body))
        self.assertEqual(calls[-1][1]["content"], updated)
        self.assertEqual(put(updated, tag), 412)
        grant("contacts-delete")
        self.assertEqual(delete(tag), 412)
        tag = self.request(path, "GET", scope=scope)[1]["ETag"]
        self.assertEqual(delete(tag), 204)
        self.assertEqual(calls[-1][1]["content"], "")
        self.assertEqual(calls[-1][1]["expected"], digest(updated))
        self.assertEqual(len(calls), 3)
        for response, code in [
            (None, 502),
            ({"error": "conflict"}, 412),
            ({"accepted": 1}, 502),
            ({"error": "invalid"}, 400),
            ({"error": "unavailable"}, 503),
            ({"accepted": True, "error": "invalid"}, 502),
        ]:
            reply = response
            before = len(calls)
            self.assertEqual(put(body), code)
            self.assertEqual(len(calls), before + 1)
        reply = {"accepted": True}
        revoke = True
        before = len(calls)
        self.assertEqual(put(body), 403)
        self.assertEqual(len(calls), before)
        self.assertEqual(put(body), 401)
