"""Offline multi-account DAV checks. All remote operations are simulated."""

import contextlib
import json
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

import httpx

ROOT = Path(__file__).resolve().parents[1]
(WHEEL,) = (ROOT / "vendor").glob("protonlite-*.whl")
try:
    with patch.object(sys, "path", [str(WHEEL), *sys.path]):
        import vultidav as server
except ModuleNotFoundError as exc:
    if exc.name in {"radicale", "waitress", "tomllib"}:
        raise unittest.SkipTest("Requires Python 3.11+ and optional DAV dependencies")
    raise

dav = server.dav
EXAMPLE = ROOT / "deploy/vultidav/example.toml"


class MultiUser(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.accounts, _, _ = server.configuration(EXAMPLE)
        self.capacity = server.Capacity(1)
        self.devices = {}
        self.clients = {}
        self.auth = {}
        self.apps = {}
        self.open_session = self.stack.enter_context(
            patch.object(
                server.sdk.ProtonProvider, "from_session", side_effect=self.connect
            )
        )
        for key, account in self.accounts.items():
            state = server.private(self.root / key)
            client = self.clients[key] = Mock()
            client.addresses.return_value = [
                {"Email": account.address, "Send": 1, "Status": 1, "Keys": [1]}
            ]
            client.list_calendars.return_value = [
                {"ID": alias, "Name": name} for alias, name in account.names.items()
            ]
            client.api.get.return_value = {"User": {"ID": key}}
            saved = server.binding(account, client)
            (state / "binding.json").write_text(json.dumps(saved))
            (state / "session.json").touch(mode=0o600)
            client.api.get.return_value = {"Contacts": [{"ID": "same"}], "Total": 1}
            client.read_vcard.return_value = (
                f"BEGIN:VCARD\r\nVERSION:3.0\r\nUID:one\r\nFN:{key}\r\nTEL:0412345678\r\nEND:VCARD\r\n",
                "original",
            )
            client.list_events.return_value = []
            devices = self.devices[key] = server.devices_for(
                state, server.read_policy(account, state)
            )
            password = devices.pair("phone", profiles={})
            self.auth[key] = ("vultimail", password)
            self.apps[key] = server.tenant(account, state, self.capacity, self.stack)
        self.web = self.stack.enter_context(
            httpx.Client(
                transport=httpx.WSGITransport(
                    app=server.router(self.accounts, self.apps)
                ),
                base_url="https://dav.example.org",
            )
        )

    def connect(self, path, policy):
        self.assertEqual(path.parent.name, policy["user_id"])
        return server.sdk.ProtonProvider(self.clients[policy["user_id"]], policy)

    def ready(self, path, auth):
        for _ in range(200):
            result = self.web.get(path, auth=auth)
            if result.status_code != 503:
                return result
            time.sleep(0.01)
        self.fail("Collection never loaded")

    def test_contacts_are_isolated_even_with_matching_uids(self):
        url = f"/vulti/contacts/{dav.digest('one')}.vcf"
        password = self.auth["alex"][1]
        for auth in (
            None,
            ("nobody", "x"),
            ("vultimail", password.split(".")[1]),
            ("vultimail", password.replace("alex.", "sam.", 1)),
            ("alex@example.org", password),
            ("vultimail", "missing." + password),
        ):
            self.assertEqual(self.web.get(url, auth=auth).status_code, 401)
        self.open_session.assert_not_called()
        alex = self.ready(url, self.auth["alex"])
        self.assertEqual(alex.status_code, 200)
        self.assertIn("FN:alex", alex.text)
        self.assertIn("TEL:0412345678", alex.text)
        self.open_session.assert_called_once()
        self.assertEqual(
            self.web.get("/vulti/default/", auth=self.auth["alex"]).status_code, 403
        )
        self.clients["alex"].list_events.assert_not_called()
        sam = self.ready(url, self.auth["sam"])
        self.assertIn("FN:sam", sam.text)
        self.assertNotEqual(alex.headers["etag"], sam.headers["etag"])
        self.clients["alex"].save_vcard.return_value = "same"
        new = alex.text.replace("FN:alex", "FN:changed")
        self.clients["alex"].read_vcard.side_effect = [
            self.clients["alex"].read_vcard.return_value,
            (new, "edited"),
        ]
        r = self.web.put(
            url,
            auth=self.auth["alex"],
            content=new,
            headers={"If-Match": alex.headers["etag"], "Content-Type": "text/vcard"},
        )
        self.assertEqual(r.status_code, 204)
        self.clients["alex"].save_vcard.assert_called_once()
        self.clients["sam"].save_vcard.assert_not_called()
        self.assertIn("FN:sam", self.web.get(url, auth=self.auth["sam"]).text)
        (self.root / "alex" / "phone.device").unlink()
        self.assertEqual(self.web.get(url, auth=self.auth["alex"]).status_code, 401)

    def test_qr_routes_once_and_honors_calendar_grant(self):
        a = self.accounts["alex"]
        ticket = self.devices["alex"].pair(
            "pixel", a.origin, profiles={"default": a.profiles["default"]}
        )
        path = f"/pair/alex/{ticket}.json"
        for wrong in (path.replace("alex", "sam"), path.replace("alex/", "")):
            self.assertEqual(self.web.get(wrong).status_code, 404)
        auth = self.web.get(path).json()["basicAuth"]
        self.assertEqual(self.web.get(path).status_code, 404)
        self.assertEqual(auth["username"], "vultimail")
        self.assertTrue(auth["password"].startswith("alex."))
        credentials = (auth["username"], auth["password"])
        result = self.web.request(
            "PROPFIND", "/vulti/", headers={"Depth": "1"}, auth=credentials
        )
        self.assertEqual(result.status_code, 207)
        self.assertIn("/vulti/default/", result.text)
        self.assertNotIn("calendar-2", result.text)
        self.assertEqual(
            self.web.get("/vulti/calendar-2/", auth=credentials).status_code, 403
        )
        self.ready("/vulti/default/any.ics", credentials)
        self.ready("/vulti/contacts/any.vcf", credentials)
        self.clients["alex"].list_events.assert_called()
        self.clients["sam"].list_events.assert_not_called()

    def test_calendar_write_is_bound_to_both_user_and_calendar(self):
        state = self.root / "alex"
        policy = server.read_policy(self.accounts["alex"], state)
        pins = self.devices["alex"].pins["active"]
        backend = server.Backend(state / "session.json", policy, pins, self.capacity)
        client = self.clients["alex"]
        client.save_ical.return_value = "event"
        for pin in [pins["default"], self.devices["sam"].pins["active"]["calendar-2"]]:
            with self.assertRaises(dav.ConnectorFailure):
                backend(
                    "save_event",
                    calendar="calendar-2",
                    calendar_identity=pin,
                    icalendar="test",
                )
        client.save_ical.assert_not_called()
        backend(
            "save_event",
            calendar="calendar-2",
            calendar_identity=pins["calendar-2"],
            icalendar="test",
        )
        client.save_ical.assert_called_once_with("calendar-2", "test", "", "")
        self.clients["sam"].save_ical.assert_not_called()
        for method in ("send_email", "delete_contact", "delete_event"):
            with self.assertRaises(PermissionError):
                backend(method)

    def test_slow_user_cannot_occupy_all_http_workers(self):
        entered = threading.Barrier(3, timeout=3)
        resume = threading.Event()

        def slow(env, start):
            entered.wait()
            resume.wait(3)
            return server.response(start, "200 OK")

        self.apps["alex"] = slow
        self.apps["sam"] = lambda env, start: server.response(start, "200 OK")
        with ThreadPoolExecutor(max_workers=2) as pool:
            requests = [
                pool.submit(self.web.get, "/", auth=self.auth["alex"]) for _ in range(2)
            ]
            try:
                entered.wait()
                busy = self.web.get("/", auth=self.auth["alex"])
                self.assertEqual(
                    (busy.status_code, busy.headers["retry-after"]), (503, "5")
                )
                self.assertEqual(
                    self.web.get("/", auth=self.auth["sam"]).status_code, 200
                )
            finally:
                resume.set()
            self.assertTrue(all(f.result().status_code == 200 for f in requests))

    def test_unavailable_user_and_invalid_identity(self):
        state = self.root / "alex"
        data = json.loads((state / "binding.json").read_text())
        data["address"] = self.accounts["sam"].address
        (state / "binding.json").write_text(json.dumps(data))

        def check(app, **options):
            self.assertEqual(options["listen"], "127.0.0.1:5232")
            with httpx.Client(
                transport=httpx.WSGITransport(app=app),
                base_url="https://dav.example.org",
            ) as web:
                self.assertEqual(
                    web.options("/", auth=self.auth["alex"]).status_code, 401
                )
                self.assertEqual(
                    web.options("/", auth=self.auth["sam"]).status_code, 200
                )

        # These OPTIONS requests only check routing. Do not start a background
        # scan that can outlive this temporary server and its SQLite connection.
        with (
            patch.object(server, "serve", check),
            patch.object(dav.Collection, "start_refresh"),
        ):
            server.run_server(self.root, self.accounts, 1, 5232)

    def test_config_and_enrollment_fail_closed(self):
        for change in (
            ("sam@example", "alex@example"),
            ("max_parallel = 1", "max_parallel = 0"),
            ("users.alex", 'users."../alex"'),
            ("https://", "http://"),
            ("port = 5232", 'password = "bad"'),
        ):
            path = self.root / "bad.toml"
            path.write_text(EXAMPLE.read_text().replace(*change))
            with self.assertRaises(ValueError):
                server.configuration(path)
        self.clients["alex"].api.get.return_value = {"User": {"ID": "alex"}}
        with self.assertRaises(PermissionError):
            server.binding(self.accounts["sam"], self.clients["alex"])
        self.clients["alex"].list_calendars.return_value *= 2
        with self.assertRaises(ValueError):
            server.binding(self.accounts["alex"], self.clients["alex"])


class Fairness(unittest.TestCase):
    def test_single_slot_yields_after_failure(self):
        capacity = server.Capacity(1)
        a, b = threading.Lock(), threading.Lock()
        order = []

        def work(lock):
            with capacity.turn(lock):
                order.append(lock)

        with ThreadPoolExecutor(max_workers=2) as pool:
            with self.assertRaises(TimeoutError), capacity.turn(a):
                same = pool.submit(work, a)
                other = pool.submit(work, b)
                for _ in range(200):
                    if capacity.line:
                        break
                    time.sleep(0.005)
                self.assertEqual(list(capacity.line), [b])
                self.assertFalse(order)
                raise TimeoutError()
            other.result(2)
            same.result(2)
        self.assertEqual(order, [b, a])
        self.assertEqual(capacity.free, 1)
