"""Offline DAV protocol tests with a deterministic MCP double."""

import datetime as dt
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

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
            self.call, self.db, ["default"], self.devices, allow_delete
        )
        self.client = httpx.Client(
            transport=httpx.WSGITransport(app=app),
            auth=("vulti", "p" * 43),
            base_url="https://dav.example",
        )
        self.addCleanup(self.client.close)

    def call(self, name, **args):
        self.calls.append((name, args))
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

    def test_delta_and_partial_failure(self):
        bridge = dav.Bridge(None, self.call, self.db, ["default"])
        col = bridge.collections["vulti/contacts"]
        self.data["contact-1"] = CARD
        token, added = col.sync()
        self.assertEqual(len(added), 1)
        self.assertEqual(col.sync(token)[1], [])
        self.data["contact-2"] = CARD
        col.expires = 0
        with self.assertRaises(RuntimeError):
            col.sync(token)
        self.assertEqual(list(col.rows), added)
        self.data.clear()
        self.assertEqual(col.sync(token)[1], added)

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

    def test_phone_only_contact_is_rejected(self):
        r = self.client.put(
            "/vulti/contacts/new.vcf",
            content=CARD.replace("EMAIL:test@example.org", "TEL:12345"),
            headers={"Content-Type": "text/vcard"},
        )
        self.assertEqual(r.status_code, 400)
        self.assertFalse(self.data)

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
        caps["status"]["calendar"] = "disabled"
        call = await dav.checked(session, contacts_only=True)
        with self.assertRaises(PermissionError):
            await call("list_events", {})
        caps["status"]["contacts"] = "unavailable"
        with self.assertRaises(PermissionError):
            await dav.checked(session)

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
                if name == "save_contact":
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
