"""Offline DAV protocol tests with a deterministic MCP double."""

import datetime as dt
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx

try:
    import vultimail_dav as dav
except ModuleNotFoundError as exc:
    if exc.name in ("radicale", "waitress"):
        raise unittest.SkipTest("Optional DAV dependencies not installed")
    raise

CARD = "BEGIN:VCARD\r\nVERSION:3.0\r\nUID:c1\r\nFN:Test\r\nEMAIL:test@example.org\r\nEND:VCARD\r\n"
DAY = dt.datetime.now(dav.UTC).strftime("%Y%m%d")
EVENT = f"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//EN
BEGIN:VEVENT
UID:e1
DTSTAMP:{DAY}T080000Z
DTSTART:{DAY}T100000Z
DTEND:{DAY}T110000Z
SUMMARY:Meet
END:VEVENT
END:VCALENDAR
""".replace("\n", "\r\n")


class Protocol(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.data = {}
        self.calls = []
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.devices = dav.Devices(Path(temp.name))
        (Path(temp.name) / "legacy.device").write_text(dav.digest("p" * 43))
        self.open()

    def open(self, allow_delete=False):
        app = dav.application(
            self.call, self.db, ["default"], self.devices, allow_delete, background=False
        )
        self.client = httpx.Client(
            transport=httpx.WSGITransport(app=app),
            auth=("vulti", "p" * 43),
            base_url="https://dav.example",
        )
        self.addCleanup(self.client.close)

    def call(self, name, **args):
        self.calls.append((name, args))
        if name == "list_contact_records":
            ids = [k for k in self.data if k.startswith("contact")]
            return {
                "items": [{"contact_id": k} for k in ids],
                "total": len(ids),
                "more": False,
            }
        if name.startswith("list_"):
            kind = name[5:-1]
            ids = [k for k in self.data if k.startswith(kind)]
            return {"items": [{kind + "_id": key} for key in ids], "more": False}
        if name.startswith("read_"):
            key = args["path"]
            return {
                "path": key,
                "content": self.data[key],
                "etag": dav.digest(self.data[key]),
            }
        if name.startswith("delete_"):
            key = args[name[7:] + "_id"]
            assert args["snapshot"] == dav.digest(self.data[key])
            del self.data[key]
            return {"deleted": True}
        if name == "update_event":
            key = args["event_id"]
            assert args["snapshot"] == dav.digest(self.data[key])
            self.data[key] = (
                self.data[key]
                .replace("Meet", args["title"])
                .replace("100000", "093000")
            )
            return {"updated": True}
        if name in ("save_event", "save_contact"):
            key = args.get("path") or name[5:] + "-1"
            if key in self.data:
                assert args["etag"] == dav.digest(self.data[key])
            self.data[key] = args.get("vcard") or args["icalendar"]
            return {"path": key}
        raise AssertionError(name)

    def test_pixel_pairing(self):
        user = "jp@thor.am"
        base = "https://dav.thor.am"
        token = self.devices.enroll("pixel", user, base)
        path = "/pair/" + token + ".json"
        self.assertEqual(
            dav.setup_uri(base, user, token), "davx5://setup?config=" + base + path
        )
        self.assertEqual(dav.setup_uri(base, user), "davx5://jp%40thor.am@dav.thor.am/")
        response = self.client.get(path, auth=None)
        self.assertEqual(response.headers["cache-control"], "no-store")
        profile = response.json()
        self.assertEqual(profile["baseRoot"], base)
        self.assertEqual(profile["basicAuth"]["username"], user)
        password = profile["basicAuth"]["password"]
        self.assertEqual(self.client.get(path, auth=None).status_code, 404)
        self.assertEqual(
            self.client.request("PROPFIND", "/", auth=("vulti", password)).status_code,
            401,
        )
        self.assertEqual(
            self.client.request("PROPFIND", "/", auth=(user, password)).status_code, 207
        )
        file = self.devices.state / "pixel.device"
        self.assertNotIn(password, file.read_text())
        self.assertNotIn(token, file.read_text())
        with patch.object(dav.time, "time", return_value=dav.time.time() + 600):
            self.assertTrue(self.devices.match(password, user))
        file.unlink()
        self.assertFalse(self.devices.match(password, user))

    def test_expiry(self):
        base = "https://dav.example.org"
        ticket = self.devices.enroll("pixel", "user", base)
        unused = self.devices.enroll("second", "user", base)
        password = self.devices.match(ticket)["basicAuth"]["password"]
        with patch.object(dav.time, "time", return_value=dav.time.time() + 600):
            self.assertFalse(self.devices.match(unused))
            self.assertFalse(self.devices.match(password, "user"))
        for url in (
            "http://dav.example",
            "https://user@example.org",
            "https://dav.example/a",
        ):
            with self.assertRaises(ValueError):
                dav.origin(url)

    def test_throttle_bad_device_and_ticket_guesses(self):
        for _ in range(30):
            self.assertEqual(
                self.client.get("/", auth=("vulti", "x" * 43)).status_code, 401
            )
            self.assertEqual(
                self.client.get("/pair/" + "x" * 43 + ".json", auth=None).status_code,
                404,
            )
        self.assertEqual(self.client.get("/", auth=None).status_code, 429)
        with patch.object(
            dav.time, "monotonic", return_value=dav.time.monotonic() + 61
        ):
            self.assertEqual(self.client.get("/", auth=None).status_code, 401)
        self.assertFalse(self.calls)

    def test_discovery(self):
        self.assertEqual(self.client.get("/", auth=None).status_code, 401)
        self.assertEqual(
            self.client.get("/", auth=("vulti", "x" * 43)).status_code, 401
        )
        self.assertFalse(self.calls)
        for kind in ("caldav", "carddav"):
            r = self.client.request("PROPFIND", "/.well-known/" + kind)
            self.assertIn(r.status_code, (301, 302, 307, 308))
        r = self.client.request("PROPFIND", "/vulti/", headers={"Depth": "1"})
        self.assertEqual(r.status_code, 207)
        self.assertIn("/vulti/default/", r.text)
        self.assertIn("/vulti/contacts/", r.text)

    def test_update_confirmed_pixel_without_changing_password(self):
        devices = dav.Devices(self.devices.state, managed=True)
        user = "owner@example.org"
        ticket = devices.enroll("pixel", user, "https://dav.example")
        scopes = ["default", "calendar-2"]
        with self.assertRaises(ValueError):
            devices.set_calendars("pixel", user, scopes)
        password = devices.match(ticket)["basicAuth"]["password"]
        with self.assertRaises(ValueError):
            devices.set_calendars("pixel", user, scopes)
        self.assertEqual(devices.match(password, user), {"contacts"})
        with self.assertRaises(ValueError):
            devices.set_calendars("pixel", "other", scopes)
        devices.set_calendars("pixel", user, scopes)
        self.assertEqual(devices.match(password, user), {"contacts", *scopes})
        self.assertFalse(devices.match(ticket))
        devices.set_calendars("pixel", user, [])
        self.assertEqual(devices.match(password, user), {"contacts"})
        self.assertEqual(devices.match("p" * 43, "vulti"), {"contacts"})

    def test_managed_calendar_profiles(self):
        import xml.etree.ElementTree as ET

        profiles = {
            "default": ("273EB2", "Owner's Calendar"),
            "calendar-7": ("8080FF", "Shared Calendar"),
        }
        devices = dav.Devices(self.devices.state, managed=True)
        owner = ("vulti", devices.enroll("old", "vulti", calendar=True))
        ticket = devices.enroll(
            "family", "vulti", "https://dav.example", calendar=True, aliases=profiles
        )
        family = ("vulti", devices.match(ticket)["basicAuth"]["password"])
        app = dav.application(self.call, self.db, profiles, devices, background=False)
        with httpx.Client(
            transport=httpx.WSGITransport(app=app), base_url="https://dav.example"
        ) as client:

            def discover(auth):
                response = client.request(
                    "PROPFIND",
                    "/vulti/",
                    auth=auth,
                    headers={"Depth": "1", "Content-Type": "application/xml"},
                    content='<D:propfind xmlns:D="DAV:" xmlns:A="http://apple.com/ns/ical/"><D:prop><D:displayname/><A:calendar-color/></D:prop></D:propfind>',
                )
                self.assertEqual(response.status_code, 207)
                return {
                    row.findtext("{DAV:}href"): (
                        row.findtext(".//{DAV:}displayname"),
                        row.findtext(".//{http://apple.com/ns/ical/}calendar-color"),
                    )
                    for row in ET.fromstring(response.content).findall("{DAV:}response")
                }

            path = "/vulti/calendar-7/"
            self.assertNotIn(path, discover(owner))
            self.assertNotIn("/vulti/default/", discover(("vulti", "p" * 43)))
            result = discover(family)
            for alias, (color, name) in profiles.items():
                self.assertEqual(result[f"/vulti/{alias}/"], (name, "#" + color + "FF"))
            self.assertNotIn(path, discover(owner))
            url = path + "meeting.ics"
            for verb in ("GET", "REPORT", "PUT", "PROPFIND"):
                self.assertEqual(client.request(verb, url, auth=owner).status_code, 403)
            response = client.put(
                url,
                auth=family,
                content=EVENT,
                headers={"Content-Type": "text/calendar"},
            )
            self.assertEqual(response.status_code, 201)
            create = next(args for name, args in self.calls if name == "save_event")
            self.assertEqual(create["calendar"], "calendar-7")
            before = client.get(url, auth=family)
            self.assertIn("SUMMARY:Meet", before.text)
            updated = client.put(
                url,
                auth=family,
                content=EVENT.replace("Meet", "Updated"),
                headers={
                    "If-Match": before.headers["etag"],
                    "Content-Type": "text/calendar",
                },
            )
            self.assertEqual(updated.status_code, 204)
            self.assertIn("SUMMARY:Updated", client.get(url, auth=family).text)
            self.assertEqual(client.get(url, auth=owner).status_code, 403)

    def test_managed_device_grants(self):
        self.devices = dav.Devices(self.devices.state, managed=True)
        user = "owner@example.org"
        token = self.devices.enroll("iphone", user, calendar=True)
        self.open()
        path = "/vulti/default/"
        home = "/vulti/"

        def discover(auth):
            return self.client.request(
                "PROPFIND", home, headers={"Depth": "1"}, auth=auth
            )

        phone = (user, token)
        for restricted in [
            ("vulti", "p" * 43),
            (user, self.devices.enroll("old", user)),
        ]:
            result = discover(restricted)
            self.assertEqual(result.status_code, 207)
            self.assertNotIn(path, result.text)
            self.assertIn("/vulti/contacts/", result.text)
            for verb in ("GET", "PROPFIND", "REPORT", "PUT"):
                self.assertEqual(
                    self.client.request(
                        verb, path + "test.ics", auth=restricted
                    ).status_code,
                    403,
                )
            self.assertIn(path, discover(phone).text)
        self.assertEqual(
            self.client.put(
                path + "test.ics",
                content=EVENT,
                auth=phone,
                headers={"Content-Type": "text/calendar"},
            ).status_code,
            201,
        )
        self.assertIn(
            "SUMMARY:Meet", self.client.get(path + "test.ics", auth=phone).text
        )
        self.assertEqual(self.client.get(path + "test.ics").status_code, 403)
        self.assertEqual(
            self.client.delete(path + "test.ics", auth=phone).status_code, 403
        )
        self.assertEqual(
            next(c for c in self.calls if c[0] == "save_event")[1]["calendar"],
            "default",
        )
        ticket = self.devices.enroll("dual", user, "https://dav.example", calendar=True)
        credentials = self.devices.match(ticket)["basicAuth"]
        self.assertIn(path, discover((user, credentials["password"])).text)

    def test_calendar_loading_does_not_block_contacts(self):
        import threading
        import time

        entered, release, done = threading.Event(), threading.Event(), threading.Event()
        self.data["contact-1"] = CARD
        self.data["event-1"] = EVENT

        def slow(name, **args):
            if name == "list_events":
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("Discovery blocked")
            return self.call(name, **args)

        client = self.background_client(slow, ["default"])
        self.addCleanup(release.set)
        self.assertTrue(entered.wait(3))
        path = "/vulti/default/"
        r = client.request("PROPFIND", "/vulti/", headers={"Depth": "1"})
        self.assertIn("Proton default", r.text)
        self.assertIn("503 Service Unavailable", r.text)
        self.assertEqual(client.request("REPORT", path).status_code, 503)
        contact = "/vulti/contacts/" + dav.digest("c1") + ".vcf"
        deadline = time.monotonic() + 3
        while client.get(contact).status_code != 200:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        release.set()
        url = path + dav.digest("e1") + ".ics"
        while time.monotonic() < deadline:
            if "SUMMARY:Meet" in client.get(url).text:
                done.set()
                break
            time.sleep(0.02)
        self.assertTrue(done.is_set())
        self.assertTrue(
            all(
                args["calendar"] == "default"
                for method, args in self.calls
                if method == "list_events"
            )
        )

    def background_client(self, call, calendars=()):
        gateway = dav.application(call, self.db, calendars, self.devices)
        client = httpx.Client(
            transport=httpx.WSGITransport(app=gateway),
            auth=("vulti", "p" * 43),
            base_url="https://dav.example",
        )
        self.addCleanup(client.close)
        return client

    def test_cold_pixel_discovery_and_bulk_sync(self):
        import threading
        import time
        from xml.etree import ElementTree

        blocked, resume = threading.Event(), threading.Event()
        self.addCleanup(resume.set)
        requests = []
        total = 2969
        phone = CARD.replace(
            "VERSION:3.0", "VERSION:4.0\r\nPRODID:-//Test//EN"
        ).replace("EMAIL:test@example.org", "TEL:tel:+15550100")

        def slow(name, **args):
            self.assertEqual(name, "list_contact_records")
            page = args["page"]
            export = args.get("export", False)
            requests.append((export, page))
            if not export and page == 4 and requests.count((False, 4)) == 1:
                raise dav.ConnectorFailure("private")
            if export and page == 57 and requests.count((True, 57)) == 1:
                raise TimeoutError("private")
            if export and page == 38 and requests.count((True, 38)) == 1:
                raise dav.ContactReadThrottle(1)
            if export and page == 59:
                blocked.set()
                if not resume.wait(10):
                    raise RuntimeError("Discovery blocked on the export")
            size = 50 if export else 500
            start = size * page
            items = [
                {
                    "contact_id": str(n),
                    "content": (phone if n < 1970 else CARD).replace(
                        "UID:c1", f"UID:c{n}"
                    ),
                }
                for n in range(start, min(start + size, total))
            ]
            return {"items": items, "total": total, "more": start + size < total}

        with patch.object(dav.time, "sleep") as sleep:
            client = self.background_client(slow)
            self.assertTrue(blocked.wait(5))
            self.assertEqual([c.args[0] for c in sleep.call_args_list], [30, 2, 30])
        path = "/vulti/contacts/"
        headers = {"Depth": "0", "Content-Type": "application/xml"}
        props = (
            '<D:propfind xmlns:D="DAV:" xmlns:S="http://calendarserver.org/ns/">'
            "<D:prop><D:resourcetype/><D:displayname/><D:sync-token/><D:getetag/>"
            "<S:getctag/><D:getcontentlength/></D:prop></D:propfind>"
        )
        report = (
            '<D:sync-collection xmlns:D="DAV:"><D:sync-token/>'
            "<D:sync-level>1</D:sync-level><D:prop><D:getetag/></D:prop></D:sync-collection>"
        )
        self.assertEqual(client.request("OPTIONS", path).status_code, 200)
        for url, depth, body in (("/vulti/", "1", ""), (path, "0", props)):
            r = client.request(
                "PROPFIND", url, headers={**headers, "Depth": depth}, content=body
            )
            self.assertEqual(r.status_code, 207)
            self.assertIn("Proton Contacts", r.text)
            self.assertNotIn("https://vultimail.invalid/sync/", r.text)
            xml = ElementTree.fromstring(r.content)
            statuses = [
                s.findtext("{DAV:}status")
                for s in xml.iter("{DAV:}propstat")
                if s.find("{DAV:}prop/{DAV:}sync-token") is not None
            ]
            self.assertEqual(statuses, ["HTTP/1.1 503 Service Unavailable"])
        for verb, url in (
            ("REPORT", path),
            ("GET", path),
            ("PROPFIND", path),
            ("GET", path + "a.vcf"),
            ("PUT", path + "a.vcf"),
        ):
            r = client.request(verb, url, headers={"Depth": "1"})
            self.assertEqual(r.status_code, 503)
            self.assertEqual(r.headers["retry-after"], "30")
            self.assertNotIn("sync-token", r.text)
        self.assertEqual(client.get(path, auth=None).status_code, 401)
        self.assertEqual(requests.count((False, 0)), 1)
        resume.set()
        deadline = time.monotonic() + 10
        while True:
            r = client.request("REPORT", path, headers=headers, content=report)
            if r.status_code != 503 or time.monotonic() >= deadline:
                break
            time.sleep(0.02)
        self.assertEqual(r.status_code, 207)
        xml = ElementTree.fromstring(r.content)
        self.assertTrue(xml.findtext("{DAV:}sync-token"))
        self.assertEqual(len(xml.findall("{DAV:}response")), total)
        hrefs = "".join(
            f"<D:href>{path}{dav.digest(f'c{n}')}.vcf</D:href>" for n in range(50)
        )
        multiget = (
            '<C:addressbook-multiget xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:carddav">'
            "<D:prop><D:getetag/><C:address-data/></D:prop>"
            f"{hrefs}</C:addressbook-multiget>"
        )
        r = client.request("REPORT", path, headers=headers, content=multiget)
        self.assertEqual(r.status_code, 207)
        self.assertEqual(r.text.count("BEGIN:VCARD"), 50)
        self.assertEqual(requests.count((True, 38)), 2)
        self.assertEqual(requests.count((False, 4)), 2)
        self.assertEqual(requests.count((True, 57)), 2)
        self.assertEqual(len(requests), 6 + 60 + 3)
        self.assertIn("UID:c2968", client.get(path + dav.digest("c2968") + ".vcf").text)

    def test_dav_write_faults_are_local(self):
        for message, code, retry in [
            (
                "Contact write unconfirmed (APIError, HTTP 429, retry after 53s).",
                429,
                "53",
            ),
            ("Contact write unconfirmed (ContactConflict).", 412, None),
            ("Contact write unconfirmed (APIError, HTTP 409).", 409, None),
            ("Contact write unconfirmed (ValueError).", 422, None),
            ("Contact write unconfirmed (ContactValidation).", 422, None),
            ("Contact write unconfirmed (SocketTimeout).", 503, "30"),
            ("unexpected private content", 503, "30"),
        ]:
            with self.subTest(code=code):
                self.data = {"event-1": EVENT}

                def fault(name, failure=message, **args):
                    if name == "save_contact":
                        raise dav.ContactWriteFailure(failure)
                    return self.call(name, **args)

                app = dav.application(
                    fault, self.db, ["default"], self.devices, background=False
                )
                with (
                    httpx.Client(
                        transport=httpx.WSGITransport(app=app),
                        auth=("vulti", "p" * 43),
                        base_url="https://dav.example",
                    ) as client,
                    patch("sys.stderr") as log,
                ):
                    result = client.put(
                        "/vulti/contacts/phone.vcf",
                        content=CARD,
                        headers={"Content-Type": "text/vcard"},
                    )
                    self.assertEqual(result.status_code, code)
                    self.assertEqual(result.headers.get("retry-after"), retry)
                    self.assertNotIn("private content", str(log.write.call_args_list))
                    self.assertEqual(
                        client.get(
                            "/vulti/default/" + dav.digest("e1") + ".ics"
                        ).status_code,
                        200,
                    )
                    self.assertIn(
                        client.request("PROPFIND", "/.well-known/caldav").status_code,
                        (301, 302, 307, 308),
                    )
                    self.assertEqual(client.get("/", auth=None).status_code, 401)

    def test_loader_backoff_keeps_last_complete_rows_and_recovers(self):
        import threading

        for alias in ("contacts", "default"):
            delays = []
            done = threading.Event()
            self.data = {"event-1": EVENT, "contact-1": CARD}

            def call(name, delays=delays, **args):
                if len(delays) < 3:
                    raise TimeoutError("private")
                return self.call(name, **args)

            col = dav.Bridge(None, call, self.db, ["default"]).collections[
                "vulti/" + alias
            ]
            col.background = True
            col.publish({"previous": None})
            col.expires = 0

            def pause(delay, col=col, delays=delays):
                self.assertIn("previous", col.rows)
                self.assertEqual(col.health()["phase"], "retrying")
                self.assertEqual(col.health()["error"], "timeout")
                delays.append(delay)

            publish = col.publish

            def finish(rows, publish=publish, done=done):
                publish(rows)
                done.set()

            with (
                patch.object(dav.time, "sleep", pause),
                patch.object(col, "publish", finish),
            ):
                col.start_refresh()
                self.assertTrue(done.wait(2))
            self.assertEqual(delays, [30, 60, 120])
            self.assertEqual(col.health()["phase"], "ready")
            self.assertFalse(col.health()["error"])
            self.assertNotIn("previous", col.rows)
            self.assertEqual(len(col.rows), 1)

    def test_scan_retry_health_and_individual_read(self):
        requests = []

        def read(name, **args):
            requests.append(name)
            if name == "list_contact_records":
                if len(requests) == 1:
                    raise dav.DAVFailure(503, "http-502", 30)
                return dict(total=1, items=[dict(contact_id="private-id")], more=False)
            if len(requests) == 3:
                raise TimeoutError("private-data")
            return dict(path=args["path"], content=CARD, etag="tag")

        bridge = dav.Bridge(None, read, self.db, [])
        bridge.health_path = self.devices.state / "health.json"
        bridge.instance = "current"
        col = bridge.collections["vulti/contacts"]
        col.background = col.loading = True
        reports = []

        def pause(delay):
            reports.append(dav.health_report(self.devices.state, "current"))
            self.assertEqual(col.health()["records"], 0)

        with patch.object(dav.time, "sleep", pause):
            col.publish(col.load_rows())
        self.assertEqual(requests, ["list_contact_records"] * 2 + ["read_contact"] * 2)
        self.assertIn("Reading index page 1", reports[0])
        self.assertIn("Scan error http-502", reports[0])
        self.assertIn("Reading individual", reports[1])
        self.assertIn("Scan error timeout", reports[1])
        self.assertNotIn("private", str(reports))
        self.assertFalse(col.health()["step"])
        self.assertEqual(col.health()["records"], 1)

    def test_scan_retry_budget_and_permanent_error(self):
        for reason, delay, calls in (("timeout", 30, 6), ("http-403", 0, 1)):
            with patch.object(dav.time, "sleep") as sleep:
                call = Mock(side_effect=dav.DAVFailure(503, reason, delay))
                col = dav.Bridge(None, call, self.db, []).collections["vulti/contacts"]
                with self.assertRaises(dav.DAVFailure):
                    col.load_rows()
                self.assertEqual(call.call_count, calls)
                self.assertEqual(sleep.call_count, calls - 1)

    def test_snapshot_swap_during_refresh(self):
        import threading
        import time

        waiting, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        self.data["contact-1"] = CARD
        path = "/vulti/contacts/"
        url = path + "phone.vcf"
        col = dav.Bridge(None, self.call, self.db, []).collections["vulti/contacts"]
        col.bridge.reserve(col.path, "c1", "phone.vcf")
        rounds = 0

        def call(name, **args):
            nonlocal rounds
            if name == "list_contact_records":
                rounds += 1
                if rounds == 2:
                    waiting.set()
                    self.assertTrue(release.wait(5))
            return self.call(name, **args)

        client = self.background_client(call)

        def wait_for_name(name):
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if "FN:" + name in client.get(url).text:
                    return
                time.sleep(0.02)
            self.fail("Contact snapshot did not update")

        wait_for_name("Test")
        self.data["contact-1"] = CARD.replace("FN:Test", "FN:Changed")
        with patch.object(dav.time, "monotonic", return_value=time.monotonic() + 601):
            self.assertIn("FN:Test", client.get(url).text)
            self.assertTrue(waiting.wait(2))
            self.assertEqual(client.put(url, content=CARD).status_code, 503)
            self.assertIn("FN:Test", client.get(url).text)
            self.assertEqual(rounds, 2)
            release.set()
        wait_for_name("Changed")
        self.assertEqual(rounds, 2)

    def test_phone_values_survive_create_and_edit(self):
        # Even a stale setting from a previous release must have no effect.
        (self.devices.state / "phone-regions.json").write_text('["AU","AE"]')
        path = "/vulti/contacts/phone.vcf"
        for index, numbers in enumerate((
            ("0412 345 678", "04 234 5678", "0501234567"),
            ("0412345678", "+61 412 345 678", "+33 4 12 34 56 78", "020 7946 0123"),
        )):
            lines = ["TEL:" + number for number in numbers]
            card = CARD.replace("END:VCARD", "\r\n".join([*lines, "END:VCARD"]))
            headers = {"Content-Type": "text/vcard"}
            if index:
                headers["If-Match"] = self.client.get(path).headers["etag"]
            result = self.client.put(path, content=card, headers=headers)
            self.assertEqual(result.status_code, 204 if index else 201)
            for body in (self.data["contact-1"], self.client.get(path).text):
                self.assertCountEqual([line for line in body.splitlines() if line.startswith("TEL:")], lines)

    def test_contact(self):
        path = "/vulti/contacts/new.vcf"
        r = self.client.put(
            path,
            content=CARD,
            headers={"Content-Type": "text/vcard", "If-None-Match": "*"},
        )
        self.assertEqual(r.status_code, 201)
        self.open()
        r = self.client.get(path)
        self.assertIn("FN:Test", r.text)
        for headers in ({}, {"If-Match": '"stale"'}):
            self.assertIn(
                self.client.put(
                    path,
                    content=CARD,
                    headers={"Content-Type": "text/vcard", **headers},
                ).status_code,
                (412, 428),
            )
        r = self.client.put(
            path,
            content=CARD.replace("Test", "Other"),
            headers={"Content-Type": "text/vcard", "If-Match": r.headers["etag"]},
        )
        self.assertEqual(r.status_code, 204)
        self.assertIn("FN:Other", self.data["contact-1"])
        self.assertEqual(self.client.delete(path).status_code, 403)

    def test_delete(self):
        self.open(allow_delete=True)
        self.data["contact-1"] = CARD
        path = "/vulti/contacts/" + dav.digest("c1") + ".vcf"
        tag = self.client.get(path).headers["etag"]
        for bad in ("*", '"' + ("0" * 64) + '"'):
            self.assertEqual(
                self.client.delete(path, headers={"If-Match": bad}).status_code, 412
            )
        self.assertEqual(
            self.client.delete(path, headers={"If-Match": tag}).status_code, 200
        )
        self.assertFalse(self.data)

    def test_quarantine_retains_last_view_and_recovers(self):
        bridge = dav.Bridge(None, self.call, self.db, ["default"])
        col = bridge.collections["vulti/contacts"]
        self.data["contact-1"] = CARD
        token, added = col.sync()
        self.assertEqual(len(added), 1)
        self.assertEqual(col.sync(token)[1], [])
        self.data["contact-2"] = CARD.replace("Test", "Conflict")
        self.data["contact-3"] = CARD.replace("c1", "another")
        col.expires = 0
        token, changed = col.sync(token)
        self.assertEqual(changed, [dav.digest("another") + ".vcf"])
        self.assertEqual(col.rows.blocked, {added[0]: 2})
        self.assertIn("FN:Test", col.rows[added[0]][0].serialize())
        self.assertEqual(col.health()["phase"], "quarantine")
        with self.assertRaises(dav.DAVFailure):
            col.upload("other.vcf", col.rows[added[0]][0])
        with self.assertRaises(dav.DAVFailure):
            col.delete(added[0])
        del self.data["contact-1"]
        col.expires = 0
        token, changed = col.sync(token)
        self.assertEqual(changed, added)
        self.assertEqual(col.health()["phase"], "ready")
        self.assertEqual(col.reviewed(added[0])[1], "contact-2")
        self.data.clear()
        col.expires = 0
        self.assertEqual(len(col.sync(token)[1]), 2)

    def test_duplicate_uid_cold_start_order_independent_and_read_only(self):
        for kind, alias, body, uid, ext, mime in (
            ("contact", "contacts", CARD, "c1", ".vcf", "text/vcard"),
            ("event", "default", EVENT, "e1", ".ics", "text/calendar"),
        ):
            with self.subTest(kind=kind):
                self.data = {
                    kind + "-1": body,
                    kind + "-2": body.replace("Meet", "Other").replace("Test", "Other"),
                }
                path = f"/vulti/{alias}/" + dav.digest(uid) + ext
                self.open(allow_delete=True)
                result = self.client.get(path)
                self.assertEqual(result.status_code, 200)
                self.data = dict(reversed(list(self.data.items())))
                self.open(allow_delete=True)
                again = self.client.get(path)
                self.assertEqual(result.content, again.content)
                headers = {"If-Match": again.headers["etag"], "Content-Type": mime}
                self.assertEqual(self.client.put(path, content=body, headers=headers).status_code, 409)
                self.assertEqual(self.client.delete(path, headers=headers).status_code, 409)
                self.assertFalse(any(method.startswith(("save_", "update_", "delete_"))
                                     for method, _ in self.calls))

    def test_managed_health_tracks_activity_without_content(self):
        self.devices = dav.Devices(self.devices.state, managed=True)
        self.open()
        marker = self.client.get("/", auth=None).headers["x-vultimail-dav"]
        self.data["contact-1"] = CARD
        report = self.client.request(
            "REPORT", "/vulti/contacts/",
            headers={"Depth": "1", "Content-Type": "application/xml"},
            content='<A:addressbook-query xmlns:A="urn:ietf:params:xml:ns:carddav" xmlns:D="DAV:"><D:prop><D:getetag/></D:prop></A:addressbook-query>',
        )
        self.assertEqual(report.status_code, 207)
        path = "/vulti/contacts/" + dav.digest("c1") + ".vcf"
        headers = {"Content-Type": "text/vcard", "If-Match": '"stale"'}
        for _ in range(2):
            self.assertEqual(self.client.put(path, content=CARD, headers=headers).status_code, 412)
        state = self.devices.state
        file = state / "health.json"
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        data = json.loads(file.read_text())["collections"]["contacts"]
        self.assertTrue(data["scan"] and data["report"])
        self.assertEqual(data["failed"], 1)
        self.assertIn("HTTP 412", dav.health_report(state, marker))
        for private in ("test@example.org", "FN:Test", "contact-1", ".vcf", "p" * 43):
            self.assertNotIn(private, file.read_text())
        with self.assertRaises(ValueError):
            dav.health_report(state, "old")
        self.assertNotEqual(self.client.get("/health.json").status_code, 200)
        headers["If-Match"] = self.client.get(path).headers["etag"]
        self.assertEqual(self.client.put(path, content=CARD, headers=headers).status_code, 204)
        data = json.loads(file.read_text())["collections"]["contacts"]
        self.assertTrue(data["write"])
        self.assertEqual(data["failed"], 0)

    def test_health_conflict_sample_and_unwritable_status(self):
        self.devices = dav.Devices(self.devices.state, managed=True)
        self.open()
        marker = self.client.get("/", auth=None).headers["x-vultimail-dav"]
        self.data = {"contact-a": CARD, "contact-b": CARD, "contact-c": CARD}
        href = dav.digest("c1") + ".vcf"
        self.assertEqual(self.client.get("/vulti/contacts/" + href).status_code, 200)
        report = dav.health_report(self.devices.state, marker)
        self.assertIn("3 blocked in 1 conflicts", report)
        self.assertIn(dav.digest(href)[:12] + "   UID conflict", report)
        with patch.object(dav.os, "replace", side_effect=OSError()), patch("sys.stderr"):
            response = self.client.put(
                "/vulti/contacts/new.vcf",
                headers={"Content-Type": "text/vcard"},
                content=CARD.replace("UID:c1", "UID:c2"),
            )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(list(self.devices.state.glob("tmp*")), [])

    def test_calendar_report(self):
        self.data["event-1"] = EVENT
        r = self.client.request(
            "REPORT",
            "/vulti/default/",
            headers={"Depth": "1", "Content-Type": "application/xml"},
            content='<C:calendar-query xmlns:C="urn:ietf:params:xml:ns:caldav" xmlns:D="DAV:"><D:prop><D:getetag/><C:calendar-data/></D:prop><C:filter><C:comp-filter name="VCALENDAR"><C:comp-filter name="VEVENT"/></C:comp-filter></C:filter></C:calendar-query>',
        )
        self.assertEqual(r.status_code, 207)
        self.assertIn("SUMMARY:Meet", r.text)

    def test_event(self):
        path = "/vulti/default/new.ics"
        headers = {"Content-Type": "text/calendar"}
        r = self.client.put(path, content=EVENT, headers=headers)
        self.assertEqual(r.status_code, 201)
        body = EVENT.replace("Meet", "Call").replace("100000", "093000")
        r = self.client.put(
            path, content=body, headers={**headers, "If-Match": r.headers["etag"]}
        )
        self.assertEqual(r.status_code, 204)
        self.assertIn("SUMMARY:Call", self.client.get(path).text)
        args = next(a for n, a in self.calls if n == "update_event")
        self.assertEqual(args["start"], DAY + "T093000Z")
        body = EVENT.replace("UID:e1", "UID:e2\r\nATTENDEE:mailto:x@example.org")
        self.assertEqual(
            self.client.put(
                "/vulti/default/b.ics", content=body, headers=headers
            ).status_code,
            400,
        )

    def test_recurring_create(self):
        result = self.client.put(
            "/vulti/default/weekly.ics",
            content=EVENT.replace("END:VEVENT", "RRULE:FREQ=WEEKLY\r\nEND:VEVENT"),
            headers={"Content-Type": "text/calendar"},
        )
        self.assertEqual(result.status_code, 201)
        args = next(a for n, a in self.calls if n == "save_event")
        self.assertIn("RRULE:FREQ=WEEKLY", args["icalendar"])

    def test_phone_only_contact_survives_reload(self):
        r = self.client.put(
            "/vulti/contacts/new.vcf",
            content=CARD.replace("EMAIL:test@example.org", "TEL:12345"),
            headers={"Content-Type": "text/vcard"},
        )
        self.assertEqual(r.status_code, 201)
        self.open()
        result = self.client.get("/vulti/contacts/new.vcf")
        self.assertIn("TEL:12345", result.text)
        self.assertNotIn("EMAIL", result.text)
        self.assertNotIn("list_contacts", [method for method, _ in self.calls])

    def test_complete_index_beats_email_export(self):
        def call(name, **kwargs):
            if name == "read_contact":
                self.assertEqual(kwargs["path"], "49")
                return {"path": "49", "etag": "tag", "content": "phone-only"}
            self.assertEqual(name, "list_contact_records")
            if kwargs.get("export"):
                return {
                    "items": [
                        {"contact_id": str(i), "content": str(i)}
                        for i in [*range(49), 0]
                    ]
                }
            page = kwargs["page"]
            return {
                "items": [
                    {"contact_id": str(i)} for i in range(page * 25, page * 25 + 25)
                ],
                "total": 50,
                "more": page == 0,
            }

        records = dict(dav.contact_inventory(call))
        self.assertEqual(len(records), 50)
        self.assertEqual(records["49"], "phone-only")

    def test_changed_export_cannot_overwrite_contact(self):
        self.data["contact-1"] = CARD
        col = dav.Bridge(None, self.call, self.db, ["default"]).collections[
            "vulti/contacts"
        ]
        (item,) = col.get_all()
        self.data["contact-1"] = CARD.replace("FN:Test", "FN:New")
        with self.assertRaises(dav.DAVFailure):
            col.upload(item.href, item)
        self.assertNotIn("save_contact", [n for n, _ in self.calls])

    def test_incomplete_inventory(self):
        for ids in (["1"], ["1", "1"]):

            def call(name, ids=ids, **args):
                return {
                    "items": [{"contact_id": i} for i in ids],
                    "more": False,
                    "total": 2,
                }

            with self.assertRaises(RuntimeError):
                list(dav.contact_inventory(call))

    def test_sync_report(self):
        from xml.etree import ElementTree

        def sync(token):
            xml = (
                '<D:sync-collection xmlns:D="DAV:"><D:sync-token>'
                + token
                + "</D:sync-token><D:sync-level>1</D:sync-level><D:prop><D:getetag/></D:prop></D:sync-collection>"
            )
            r = self.client.request(
                "REPORT",
                "/vulti/contacts/",
                headers={"Content-Type": "application/xml", "Depth": "1"},
                content=xml,
            )
            self.assertEqual(r.status_code, 207)
            return ElementTree.fromstring(r.content)

        self.data["contact-1"] = CARD
        initial = sync("")
        token = initial.findtext("{DAV:}sync-token")
        self.assertTrue(token)
        self.assertIsNotNone(initial.find("{DAV:}response"))
        self.assertIsNone(sync(token).find("{DAV:}response"))

    def test_report(self):
        self.data["contact-1"] = CARD
        r = self.client.request(
            "REPORT",
            "/vulti/contacts/",
            headers={"Depth": "1", "Content-Type": "application/xml"},
            content='<A:addressbook-query xmlns:A="urn:ietf:params:xml:ns:carddav" xmlns:D="DAV:"><D:prop><D:getetag/><A:address-data/></D:prop></A:addressbook-query>',
        )
        self.assertEqual(r.status_code, 207)
        self.assertIn("FN:Test", r.text)


class Access(unittest.IsolatedAsyncioTestCase):
    async def test_calendar_profile_preflight(self):
        session = AsyncMock()
        session.list_tools.return_value.tools = [
            SimpleNamespace(name=n)
            for n in dav.TOOLS | {"capabilities", "list_calendars"}
        ]
        selected = ["default"]
        probes = []

        async def respond(name, args):
            if name == "capabilities":
                data = {
                    "backend": "protonlite",
                    "grants": list(dav.GRANTS),
                    "read_only": False,
                    "status": {"contacts": "connected", "calendar": "connected"},
                }
            elif name == "list_calendars":
                data = {"calendars": selected, "connected": True}
            else:
                self.assertEqual(name, "list_events")
                probes.append(args["calendar"])
                data = {"items": [], "more": False}
            return SimpleNamespace(isError=False, structuredContent=data)

        session.call_tool.side_effect = respond
        profiles = {
            "default": ("273EB2", "Primary"),
            "calendar-7": ("8080FF", "Shared"),
        }
        with self.assertRaises(PermissionError):
            await dav.checked(session, profiles=profiles)
        self.assertFalse(probes)
        selected.append("calendar-7")
        await dav.checked(session, profiles=profiles)
        self.assertEqual(probes, selected)

    async def test_relay_recovers_from_failure(self):
        import asyncio

        invoke = AsyncMock(side_effect=[TimeoutError(), RuntimeError(), {"items": []}])
        call = dav.relay_call(invoke, asyncio.get_running_loop())
        with self.assertRaises(TimeoutError):
            await asyncio.to_thread(call, "save_contact")
        with self.assertRaises(dav.ConnectorFailure):
            await asyncio.to_thread(call, "list_contact_records")
        self.assertEqual(await asyncio.to_thread(call, "list_events"), {"items": []})
        self.assertEqual(invoke.await_count, 3)

    async def test_read_diagnostics_survive_relay(self):
        import asyncio

        session = AsyncMock()
        session.list_tools.return_value.tools = [
            SimpleNamespace(name=n) for n in dav.TOOLS | {"capabilities"}
        ]
        session.call_tool.return_value = SimpleNamespace(
            isError=False,
            structuredContent={
                "backend": "protonlite",
                "grants": list(dav.GRANTS),
                "read_only": False,
                "status": {"calendar": "connected", "contacts": "connected"},
            },
        )
        call = dav.relay_call(await dav.checked(session), asyncio.get_running_loop())
        for reason in (
            "http-503",
            "timeout",
            "http-401",
            "missing-reply",
            "private-data",
        ):
            session.call_tool.return_value = SimpleNamespace(
                isError=True,
                content=[
                    SimpleNamespace(text=f"Error: Contact read failed ({reason}).")
                ],
            )
            with self.assertRaises((dav.DAVFailure, dav.ConnectorFailure)) as caught:
                await asyncio.to_thread(call, "list_contact_records", page=4)
            error = dav.dav_error(caught.exception)
            self.assertEqual(
                error.category, "connector" if reason == "private-data" else reason
            )
            self.assertEqual(error.retry, 0 if reason == "http-401" else 30)

    async def test_scopes(self):
        session = AsyncMock()
        session.list_tools.return_value.tools = [
            SimpleNamespace(name=n) for n in dav.TOOLS | {"capabilities"}
        ]
        caps = {
            "backend": "protonlite",
            "grants": list(dav.GRANTS),
            "read_only": False,
            "status": {"calendar": "connected", "contacts": "connected"},
        }
        session.call_tool.return_value = SimpleNamespace(
            isError=False, structuredContent=caps
        )
        call = await dav.checked(session)
        session.call_tool.assert_awaited_once_with(
            "capabilities", {"check_services": True}
        )
        with self.assertRaises(PermissionError):
            await call("send_email", {})
        session.list_tools.return_value.tools.extend(
            SimpleNamespace(name=n) for n in ("check_contact_account", "create_contacts")
        )
        caps["from_addresses"] = ["different@example.org"]

        async def respond(name, args):
            result = caps if name == "capabilities" else {"matches": args["address"] == "owner@example.org"}
            return SimpleNamespace(isError=False, structuredContent=result)

        session.call_tool.side_effect = respond
        with self.assertRaises(PermissionError):
            await dav.checked(session, contacts_only=True, account="other@example.org")
        await dav.checked(session, contacts_only=True, account="owner@example.org")
        caps["status"]["calendar"] = "disabled"
        call = await dav.checked(session, contacts_only=True)
        with self.assertRaises(PermissionError):
            await call("list_events", {})
        caps["status"]["contacts"] = "unavailable"
        with self.assertRaises(PermissionError):
            await dav.checked(session)

    async def test_timeout_diagnostic_survives_mcp_teardown(self):
        from contextlib import asynccontextmanager
        import anyio
        import vultimail_import as importer

        @asynccontextmanager
        async def streams(*args):
            async with anyio.create_task_group():
                yield ()

        async def invoke(name, args):
            if name == "list_contact_records":
                return {"total": 0, "more": False, "items": []}
            raise dav.ContactWriteFailure("Contact write unconfirmed (Deadline).")

        args = SimpleNamespace(account="fixture@example.org", apply=True, limit=None, batch_size=100)
        with patch.object(importer, "stdio_client", streams), patch.object(
            importer, "ClientSession", streams
        ), patch.object(importer, "checked", AsyncMock(return_value=invoke)), patch.object(importer.time, "sleep"):
            with self.assertRaisesRegex(dav.ContactWriteFailure, "Group 1 .*Deadline"):
                await importer.run(args, {"c1": CARD})

    async def test_registered_mcp_tools(self):
        from mcp.server.fastmcp import FastMCP
        from mcp.shared.memory import create_connected_server_and_client_session

        import providers

        class Offline:
            backend = "protonlite"
            supported = providers.OPERATIONS

            def dispatch(self, name, args):
                if name == "probe":
                    return {"ok": True}
                if name == "contacts":
                    return {"contact_error": "APIError", "http": 429, "retry_after": 42}
                if name == "check_contact_account":
                    return {"matches": True}
                if name == "create_contacts":
                    return {"contact_error": "APIError", "http": 429, "retry_after": 33,
                            "acknowledged": 9, "total": 10, "unconfirmed": [4],
                            "message": "private provider message"}
                if name == "save_contact":
                    if args["vcard"] == "reject":
                        return {"contact_error": "ContactCreateError", "code": 2001,
                                "message": "private provider message"}
                    return {"path": "card1"}
                if name == "read_contact":
                    return {"content": CARD, "path": args["path"], "etag": "snap"}
                raise AssertionError(name)

        server = FastMCP("offline")
        providers.register(
            server,
            Offline(),
            {"services": ["calendar", "contacts"], "grants": list(dav.GRANTS)},
        )
        async with create_connected_server_and_client_session(server) as session:
            call = await dav.checked(session, True)
            result = await call("save_contact", {"vcard": CARD})
            response = await call("read_contact", {"path": result["path"]})
            self.assertEqual(response["content"], CARD)
            with self.assertRaises(dav.ContactWriteFailure) as failure:
                await call("save_contact", {"vcard": "reject"})
            self.assertEqual(str(failure.exception),
                             "Contact write unconfirmed (ContactCreateError, Proton code 2001).")
            invoke = await dav.checked(session, contacts_only=True, account="test@example.org")
            with self.assertRaises(dav.ContactWriteFailure) as failure:
                await invoke("create_contacts", {"vcards": [CARD]})
            self.assertEqual(str(failure.exception),
                             "Contact write unconfirmed (APIError, HTTP 429, retry after 33s, 9/10 requests acknowledged, unconfirmed 4).")
            from vultimail_import import recovery_policy
            self.assertEqual(recovery_policy(failure.exception, list(range(100))), (33, set(range(30, 40))))
            with self.assertRaises(dav.ContactReadThrottle) as throttle:
                await invoke("list_contact_records", {"page": 40, "export": True})
            self.assertEqual(throttle.exception.delay, 42)


class AndroidMigration(unittest.TestCase):
    def test_preview_pilot_resume_and_verify(self):
        from vultimail_import import migrate, prepare

        data = b"BEGIN:VCARD\r\nVERSION:2.1\r\nFN;CHARSET=UTF-8;ENCODING=QUOTED-PRINTABLE:Jo=C3=AB=\r\n\r\nN:Test;;;;\r\nTEL;CELL:+61412345678\r\nPHOTO;ENCODING=BASE64;JPEG:YWJj\r\n ZGVm\r\nEND:VCARD\r\n"
        cards = prepare(data * 2)
        self.assertEqual(len(cards), 2)
        self.assertEqual(cards, prepare(data * 2))
        for card in cards.values():
            self.assertIn("VERSION:4.0", card)
            self.assertIn("PRODID:-//protonlite//EN", card)
            self.assertIn("FN:Joë", card)
            self.assertIn("TEL;TYPE=CELL:+61412345678", card)
            self.assertIn("PHOTO:data:image/jpeg;base64,YWJjZGVm", card)
            self.assertNotIn("EMAIL", card)
        db = {}

        def call(name, **args):
            if name == "list_contact_records":
                return {
                    "items": [{"contact_id": i, "content": db[i]} for i in db],
                    "total": len(db),
                    "more": False,
                }
            if name == "read_contact":
                return {"path": args["path"], "etag": "t", "content": db[args["path"]]}
            self.assertEqual(name, "create_contacts")
            self.assertEqual(set(args), {"vcards"})
            paths = []
            for vcard in args["vcards"]:
                handle = str(len(db) + 1)
                db[handle] = vcard
                paths.append(handle)
            return {"paths": paths}

        migrate(call, cards)
        self.assertFalse(db)
        migrate(call, cards, True, limit=1)
        self.assertEqual(len(db), 1)
        migrate(call, cards, True)
        migrate(call, cards, True)
        self.assertEqual(len(db), 2)
        db["1"] = db["1"].replace("Joë", "Changed")
        with self.assertRaises(ValueError):
            migrate(call, cards, True)
        self.assertEqual(len(db), 2)

    def test_v4_email_grouping_and_stable_uid(self):
        from vultimail_import import prepare
        import hashlib
        import uuid

        source = b"BEGIN:VCARD\nVERSION:2.1\nFN:Test\nEMAIL;HOME;INTERNET:test@example.org\nEND:VCARD\n"
        digest = hashlib.sha256(b"FN:Test\r\nEMAIL;TYPE=HOME;TYPE=INTERNET:test@example.org").hexdigest()
        uid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"vultimail:android:{digest}:1"))
        card = prepare(source)[uid]
        self.assertIn("item1.EMAIL;PREF=1;TYPE=HOME,INTERNET:test@example.org", card)
        self.assertEqual(card.count("UID:" + uid), 1)
        second = source.replace(b"END:VCARD", b"EMAIL;PREF:second@example.org\nEND:VCARD")
        grouped = next(iter(prepare(second).values()))
        self.assertIn("item2.EMAIL;PREF=1:second@example.org", grouped)
        self.assertIn("item1.EMAIL;PREF=2;", grouped)

    def test_fast_inventory_and_resume(self):
        from vultimail_import import migrate
        from contextlib import redirect_stdout
        from io import StringIO

        cards = {str(i): CARD.replace("UID:c1", f"UID:{i}") for i in range(2941)}
        db = {}
        sizes = []

        def call(name, **args):
            if name == "list_contact_records":
                export = args.get("export", False)
                size = 50 if export else 500
                start = size * args["page"]
                keys = list(db)[start:start + size]
                items = [{"contact_id": k, "content": db[k]} for k in keys]
                return {"total": len(db), "items": items, "more": start + size < len(db)}
            self.assertEqual(name, "create_contacts")
            sizes.append(len(args["vcards"]))
            handles = []
            for card in args["vcards"]:
                handle = str(len(db))
                db[handle] = card
                handles.append(handle)
            return {"paths": handles[::-1]}

        with redirect_stdout(StringIO()):
            migrate(call, cards, True)
            migrate(call, cards, True)
        self.assertEqual(sizes, [100] * 29 + [41])
        self.assertEqual(db, cards)

    def test_continue_after_uncertain_group(self):
        from vultimail_import import migrate, plan
        from contextlib import redirect_stdout
        from io import StringIO

        cards = {str(i): CARD.replace("UID:c1", f"UID:{i}") for i in range(1801)}
        for saved in (90, 97, 100):
            db = {}
            writes = []

            def call(name, **args):
                if name == "list_contact_records":
                    size = 50 if args.get("export") else 500
                    start = size * args["page"]
                    rows = [{"contact_id": i, "content": db[i]}
                            for i in list(db)[start:start + size]]
                    return {"total": len(db), "items": rows, "more": start + size < len(db)}
                self.assertEqual(name, "create_contacts")
                writes.append(len(args["vcards"]))
                handles = []
                for card in args["vcards"][:saved if len(writes) == 18 else 100]:
                    handle = str(len(db))
                    db[handle] = card
                    handles.append(handle)
                if len(writes) == 18:
                    raise dav.ContactWriteFailure("Contact write unconfirmed (ReadTimeout, 9/10 requests acknowledged, unconfirmed 10).")
                return {"paths": handles}

            with redirect_stdout(StringIO()), patch("vultimail_import.time.sleep"):
                migrate(call, cards, True)
            self.assertEqual(writes, [100] * 18 + ([100 - saved] if saved < 100 else []) + [1])
            self.assertEqual(plan(call, cards), [])
            self.assertEqual(db, cards)

    def test_rate_limit_and_late_commit_on_resume(self):
        from vultimail_import import migrate, plan

        cards = {str(i): CARD.replace("UID:c1", f"UID:{i}") for i in range(2941)}
        db = {str(i): CARD.replace("UID:c1", f"UID:{i}") for i in range(-28, 1987)}
        writes = []
        throttled = False
        scans = 0

        def call(name, **args):
            nonlocal scans, throttled
            if name == "list_contact_records":
                page = args["page"]
                export = args.get("export", False)
                if not export and page == 0:
                    scans += 1
                    if scans == 3:
                        db["2083"] = cards["2083"]  # delayed commit after first readback
                if export and page == 40 and not throttled:
                    throttled = True
                    raise dav.ContactReadThrottle(16)
                size = 50 if export else 500
                start = page * size
                rows = [{"contact_id": i, "content": db[i]}
                        for i in list(db)[start:start + size]]
                return {"items": rows, "total": len(db), "more": start + size < len(db)}
            self.assertEqual(name, "create_contacts")
            group = args["vcards"]
            writes.append(len(group))
            ids = []
            for card in group[:96 if len(writes) == 1 else len(group)]:
                uid = card.split("UID:")[1].splitlines()[0]
                self.assertNotIn(uid, db)
                ids.append(uid)
                db[uid] = card
            if len(writes) == 1:
                raise dav.ContactWriteFailure(
                    "Contact write unconfirmed (APIError, HTTP 429, retry after 38s, "
                    "9/10 requests acknowledged, unconfirmed 10)."
                )
            return {"paths": ids}

        with patch("vultimail_import.time.sleep") as wait:
            migrate(call, cards, True)
        self.assertEqual([c.args[0] for c in wait.call_args_list], [16, 38, 5, 10])
        self.assertEqual(writes, [100, 3] + [100] * 8 + [54])
        self.assertEqual(plan(call, cards), [])

    def test_throttled_export_retries_only_current_page(self):
        from vultimail_import import plan

        pages = []

        def call(name, **args):
            self.assertEqual(name, "list_contact_records")
            page = args["page"]
            size = 500
            if args.get("export"):
                size = 50
                pages.append(page)
                if page == 37 and pages.count(page) <= 2:
                    raise dav.ContactReadThrottle(3)
            start = page * size
            rows = [{"contact_id": str(i), "content": CARD.replace("UID:c1", f"UID:{i}")}
                    for i in range(start, min(start + size, 2015))]
            return {"total": 2015, "items": rows, "more": start + size < 2015}

        with patch("vultimail_import.time.sleep") as wait:
            self.assertEqual(plan(call, {"0": CARD.replace("UID:c1", "UID:0")}), [])
        self.assertEqual([c.args[0] for c in wait.call_args_list], [3, 4])
        self.assertEqual(pages, list(range(38)) + [37, 37] + [38, 39, 40])

    def test_permanent_failure_and_retry_limits(self):
        from vultimail_import import migrate, plan, WRITE_RETRIES
        from unittest.mock import Mock

        with patch("vultimail_import.time.sleep") as wait:
            with self.assertRaises(dav.ContactReadThrottle):
                plan(Mock(side_effect=dav.ContactReadThrottle(15)), {})
            self.assertEqual(wait.call_count, 5)
        for error, expected in (("APIError, HTTP 403", 1), ("APIError, HTTP 429", 1),
                                ("Deadline", WRITE_RETRIES + 1)):
            writes = []

            def call(name, **args):
                if name == "list_contact_records":
                    return {"total": 0, "items": [], "more": False}
                writes.append(name)
                raise dav.ContactWriteFailure(f"Contact write unconfirmed ({error}).")

            with patch("vultimail_import.time.sleep"), self.assertRaises(dav.ContactWriteFailure):
                migrate(call, {"c1": CARD}, True)
            self.assertEqual(writes, ["create_contacts"] * expected)

    def test_late_commit_conflict_and_stale_acknowledgement(self):
        from vultimail_import import reconcile
        cards = {"c1": CARD}
        with patch("vultimail_import.time.sleep"), patch("vultimail_import.plan") as scan:
            scan.side_effect = [["c1"], []]
            self.assertEqual(reconcile(None, cards, {}, ["c1"], set(), {"c1"}, 5), [])
            scan.side_effect = [["c1"]] * 4
            with self.assertRaises(RuntimeError):
                reconcile(None, cards, {}, ["c1"], set(), set(), 5)
            scan.side_effect = ValueError("Conflicting imported UID")
            with self.assertRaises(ValueError):
                reconcile(None, cards, {}, ["c1"], set(), {"c1"}, 5)

    def test_stop_on_unverified_write(self):
        from vultimail_import import migrate, batches

        cards = {str(i): CARD.replace("UID:c1", f"UID:{i}") for i in range(4)}
        for result, limit in ((["a"], 4), (["a", "a"], 4), (["a", "b"], 2)):
            calls = []

            def call(name, **args):
                calls.append(name)
                if name == "list_contact_records":
                    return {"items": [], "total": 0, "more": False}
                return {"paths": result}

            with self.assertRaises(RuntimeError):
                migrate(call, cards, True, limit=limit, batch_size=2)
            self.assertEqual(calls.count("create_contacts"), 1)
        large = {"a": "X" * 1100000, "b": "X" * 1100000}
        self.assertEqual(list(batches(large, list(large), 100)), [["a"], ["b"]])

    def test_invalid_export(self):
        from vultimail_import import prepare

        for raw in (
            b"",
            b"BEGIN:VCARD\nVERSION:2.1\n",
            b"BEGIN:VCARD\nVERSION:2.1\nFN;ENCODING=QUOTED-PRINTABLE:X=0ATEL:555\nEND:VCARD\n",
        ):
            with self.assertRaises(ValueError):
                prepare(raw)
