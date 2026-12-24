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
        self.accounts, _, _, _, _ = server.configuration(EXAMPLE)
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

    def portal(self):
        app = server.setup_gateway(
            self.root,
            self.accounts,
            {},
            self.capacity,
            self.stack,
            "https://auth.example.org",
            None,
        )
        return self.stack.enter_context(
            httpx.Client(
                transport=httpx.WSGITransport(app=app),
                base_url="https://auth.example.org",
                headers={"Origin": "https://auth.example.org"},
            )
        )

    def begin(self, client):
        response = client.post("/begin", data={"start": "setup"})
        self.assertEqual(response.status_code, 303)
        self.assertTrue(
            all(
                field in response.headers["set-cookie"]
                for field in ("HttpOnly", "SameSite=Strict", "Secure", "Path=/")
            )
        )
        waiting = client.get("/setup")
        token = client.cookies[server.web.COOKIE]
        code = server.web.reference(token)
        self.assertIn(server.web.grouped(code), waiting.text)
        self.assertNotIn("alex@example", waiting.text)
        return code

    def authorize(self, client):
        code = self.begin(client)
        with patch("builtins.input", return_value=server.web.grouped(code)):
            server.approve_browser(
                self.root, self.accounts["alex"], "https://auth.example.org"
            )
        return code

    def test_host_routing_and_cross_origin(self):
        c = self.portal()
        r = c.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("dav.example.org", r.text)
        self.assertIn("no-store", r.headers["cache-control"])
        self.assertEqual(r.headers["referrer-policy"], "same-origin")
        self.assertIn("frame-ancestors 'none'", r.headers["content-security-policy"])
        self.assertEqual(c.get("/.well-known/carddav").status_code, 404)
        self.assertEqual(
            c.get("https://dav.example.org/.well-known/caldav").status_code, 401
        )
        self.assertEqual(c.post("https://dav.example.org/family/join").status_code, 404)
        self.assertEqual(
            c.get(
                "https://other.example.org/",
                headers={"X-Forwarded-Host": "auth.example.org"},
            ).status_code,
            404,
        )
        self.assertEqual(
            c.post(
                "/begin",
                data={"start": "setup"},
                headers={"Origin": "https://dav.example.org"},
            ).status_code,
            403,
        )
        self.open_session.assert_not_called()

    def test_portal_iphone_is_scoped_and_single_use(self):
        c = self.portal()
        self.authorize(c)
        old = c.cookies[server.web.COOKIE]
        options = c.get("/setup")
        self.assertIn("alex@example.org", options.text)
        self.assertNotIn("sam@example.org", options.text)
        self.assertNotIn('id="secret"', options.text)
        form = {"phone": "iphone", "label": "personal", "cal": "calendar-2"}
        with httpx.Client(
            transport=c._transport,
            base_url="https://auth.example.org",
            headers={"Origin": "https://auth.example.org"},
        ) as other:
            self.begin(other)
            self.assertEqual(other.post("/device", data=form).status_code, 403)
        r = c.post("/device", data=form)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["cache-control"], "no-store")
        password = r.text.split('id="secret">')[1].split("<")[0]
        self.assertEqual(
            self.devices["alex"].match(password, "vultimail"),
            {"contacts", "calendar-2"},
        )
        self.assertFalse(self.devices["sam"].match(password, "vultimail"))
        c.cookies.set(server.web.COOKIE, old, domain="auth.example.org", path="/")
        self.assertEqual(
            c.post("/device", data={**form, "label": "other"}).status_code, 403
        )
        self.assertFalse((self.root / "alex" / "other.device").exists())

    def test_portal_qr_and_pending_expiry(self):
        c = self.portal()
        self.authorize(c)
        r = c.post("/device", data={"phone": "pixel", "label": "work"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("data:image/png;base64,", r.text)
        link = r.text.split('href="davx5://setup?config=')[1].split('"')[0]
        self.assertTrue(link.startswith("https://dav.example.org/pair/alex/"))
        self.assertEqual(c.get(link.replace("dav.", "auth.")).status_code, 404)
        self.assertEqual(c.get(link).json()["basicAuth"]["username"], "vultimail")
        self.assertEqual(c.get(link).status_code, 404)
        self.authorize(c)
        r = c.post("/device", data={"phone": "iphone", "label": "spare"})
        password = r.text.split('id="secret">')[1].split("<")[0]
        with patch("time.time", return_value=time.time() + 301):
            self.assertFalse(self.devices["alex"].match(password, "vultimail"))

    def test_unknown_alias_and_expired_approval(self):
        c = self.portal()
        self.authorize(c)
        form = {"phone": "iphone", "label": "test", "cal": "calendar-99"}
        self.assertEqual(c.post("/device", data=form).status_code, 403)
        self.authorize(c)
        with patch("time.time", return_value=time.time() + 901):
            self.assertEqual(
                c.post("/device", data={**form, "cal": "default"}).status_code, 403
            )
        self.assertFalse((self.root / "alex" / "test.device").exists())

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


class FamilyInvitations(unittest.TestCase):
    """Exercise the real MCP handlers and DAV endpoint with synthetic mail."""

    def setUp(self):
        from types import SimpleNamespace as Row

        from mcp.server.fastmcp import FastMCP

        import providers
        from deploy import dav_invitations as family

        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.dict(sys.modules, dav_invitations=family))
        stack.enter_context(patch.object(family, "CONFIG", self.root / "settings.json"))
        stack.enter_context(
            patch.object(family, "DATABASE", self.root / "invitations.sqlite")
        )
        self.sender = "bot@example.org"
        self.recipient = "person@example.org"
        self.origin = "https://auth.example.org"
        family.CONFIG.write_text(
            json.dumps({"sender": self.sender, "origin": self.origin})
        )
        self.policy = {
            "senders": [self.sender],
            "grants": ["send"],
            "folders": ["INBOX"],
            "blocked_senders": [],
            "user_id": "owner",
            "services": [],
        }
        client = self.client = Mock()
        reader = server.sdk.ProtonProvider(client, self.policy)
        provider = Row(
            backend="protonlite",
            supported=providers.OPERATIONS,
            dispatch=lambda name, args: server.sdk.scoped_dispatch(reader, name, args),
        )
        self.host = FastMCP("Offline invitation test")
        providers.register(self.host, provider, self.policy)
        self.message_id = reader.handle("INBOX", "reply")
        self.sent = Row(
            id="out",
            sender=Row(address=self.sender),
            headers={"Message-ID": "<direct@example.org>"},
            to=[Row(address=self.recipient)],
        )
        self.reply = Row(
            id="reply",
            sender=Row(address=self.recipient),
            headers={"In-Reply-To": ["<direct@example.org>"]},
            labels=["0"],
            time=int(time.time()) + 2,
            to=[Row(address=self.sender)],
            cc=[],
        )
        client.send.return_value = self.sent
        client.read_message.side_effect = lambda ident, decrypt: {
            "out": self.sent,
            "reply": self.reply,
        }[ident]
        self.info = self.call("dav_invitation_info")
        path = self.root / "server.toml"
        path.write_text(
            'origin="https://dav.example.org"\n'
            f'auth_origin="{self.origin}"\n[invitations]\nsender="{self.sender}"\n'
            f'public_key="{self.info["public_key"]}"\n'
        )
        accounts, _, _, self.issuer, _ = server.configuration(path)
        self.members = server.Memberships(self.root, accounts, self.issuer)
        self.web = stack.enter_context(
            httpx.Client(
                transport=httpx.WSGITransport(
                    app=server.setup_gateway(
                        self.root,
                        accounts,
                        {},
                        server.Capacity(1),
                        stack,
                        self.origin,
                        self.members,
                    )
                ),
                base_url=self.origin,
            )
        )
        self.delivery = stack.enter_context(
            patch.object(family, "deliver", side_effect=self.post)
        )
        self.assertTrue(self.call("invite_dav_member", address=self.recipient)["sent"])

    def call(self, tool, **kwargs):
        import asyncio

        return asyncio.run(
            self.host.call_tool(tool, {"sender": self.sender, **kwargs})
        )[1]

    def post(self, origin, proof):
        self.assertEqual(origin, self.origin)
        r = self.web.post(
            "/family/join",
            content=proof,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(r.status_code, 200)
        return {"verified": True, "account": r.text}

    def verify(self):
        return self.call("verify_dav_reply", message_id=self.message_id)

    def test_blank_reply_registers_exactly_one_pending_account(self):
        self.assertFalse(self.call("invite_dav_member", address=self.recipient)["sent"])
        self.client.send.assert_called_once_with(
            to=[self.recipient],
            from_address=self.sender,
            subject=self.info["subject"],
            body=self.info["body"],
        )
        body = self.info["body"]
        self.assertIn("Reply to this email to accept the invitation.", body)
        self.assertIn("Any reply within 24 hours", body)
        self.assertIn("read and update your contacts", body)
        self.assertIn("calendars you choose", body)
        self.assertEqual(body.count("https://"), 1)
        self.assertIn(self.origin + "/", body.splitlines())
        self.assertLess(body.index("1. Reply"), body.index("2. Connect"))
        self.assertLess(body.index("2. Connect"), body.index(self.origin))
        self.assertNotIn("follow_up", self.info)
        self.reply.sender.address = self.recipient.upper()
        result = self.verify()
        self.assertTrue(result["verified"])
        self.reply.body = "no"
        self.assertEqual(self.verify(), result)
        self.client.send.assert_called_once()
        self.assertTrue(
            all(
                c.kwargs["decrypt"] is False
                for c in self.client.read_message.call_args_list
            )
        )
        accounts = {}
        server.Memberships(self.root, accounts, self.issuer)
        self.assertEqual(list(accounts), [result["account"]])
        self.assertEqual(accounts[result["account"]].address, self.recipient)
        self.assertFalse((self.root / result["account"]).exists())
        self.assertNotIn("receipt", result)

    def folder_handle(self, name):
        import asyncio

        self.policy["grants"].append("folders")
        self.client.list_labels.return_value = [
            {"Type": 3, "ID": "personal-folder", "Name": name}
        ]
        self.reply.labels = ["personal-folder"]
        self.reply.subject = "Re: " + self.info["subject"]
        self.reply.unread = False
        self.client.list_messages.return_value = [self.reply]
        result = asyncio.run(
            self.host.call_tool(
                "search_emails", {"folder": "Folders/" + name, "query": self.recipient}
            )
        )[1]
        return result["messages"][0]["message_id"]

    def test_bot_folder_reply_uses_search_handle_and_checks_membership(self):
        from mcp.server.fastmcp.exceptions import ToolError

        self.message_id = self.folder_handle("bot")
        self.assertTrue(self.verify()["verified"])
        self.reply.labels = ["0"]
        with self.assertRaises(ToolError):
            self.verify()
        self.delivery.assert_called_once()
        self.client.send.assert_called_once()
        for call in self.client.read_message.call_args_list:
            self.assertIs(call.kwargs["decrypt"], False)

    def test_other_folder_and_revoked_folder_grant_cannot_verify(self):
        from mcp.server.fastmcp.exceptions import ToolError

        self.message_id = self.folder_handle("other")
        with self.assertRaises(ToolError):
            self.verify()
        self.policy["grants"].remove("folders")
        self.message_id = self.folder_handle("bot")
        self.policy["grants"].remove("folders")
        with self.assertRaises(ToolError):
            self.verify()
        self.client.read_message.assert_not_called()
        self.delivery.assert_not_called()

    def test_registration_retry_never_sends_another_email(self):
        from mcp.server.fastmcp.exceptions import ToolError

        self.delivery.side_effect = TimeoutError()
        with self.assertRaises(ToolError):
            self.verify()
        self.delivery.side_effect = self.post
        self.assertTrue(self.verify()["verified"])
        self.client.send.assert_called_once()

    def test_automatic_wrong_thread_wrong_address_and_expired(self):
        for headers in [
            {},
            {"In-Reply-To": "<different@example.org>"},
            {"Auto-Submitted": "auto-replied", **self.reply.headers},
            {"Return-Path": "<>", **self.reply.headers},
            {"X-Autoreply": "yes", **self.reply.headers},
            {"In-Reply-To": ["<direct@example.org>", "<second@example.org>"]},
        ]:
            with patch.object(self.reply, "headers", headers):
                self.assertFalse(self.verify()["verified"])
        with patch.object(self.reply.sender, "address", "other@example.org"):
            self.assertFalse(self.verify()["verified"])
        with patch.object(self.reply, "to", []):
            self.assertFalse(self.verify()["verified"])
        with patch("time.time", return_value=time.time() + 86500):
            self.assertFalse(self.verify()["verified"])
        self.delivery.assert_not_called()
        self.client.send.assert_called_once()

    def test_wrong_server_forgery_and_expiry(self):
        self.verify()
        proof = self.delivery.call_args.args[1].encode()
        headers = {"Content-Type": "application/octet-stream"}
        invalid = proof[:-1] + (b"1" if proof[-1:] == b"0" else b"0")
        for bad in (invalid, b".", b"no", proof * 20):
            self.assertEqual(
                self.web.post("/family/join", content=bad, headers=headers).status_code,
                403,
            )
        with patch("time.time", return_value=time.time() + 86401):
            self.assertEqual(
                self.web.post(
                    "/family/join", content=proof, headers=headers
                ).status_code,
                403,
            )
        foreign = server.InvitationPolicy(
            "https://other.example.org", self.sender, self.issuer.public_key
        )
        with self.assertRaises(ValueError):
            foreign.verify(proof)

    def test_scope_revoked(self):
        from mcp.server.fastmcp.exceptions import ToolError

        self.policy["grants"].clear()
        with self.assertRaises(ToolError):
            self.verify()
        self.delivery.assert_not_called()
        self.client.send.assert_called_once()
