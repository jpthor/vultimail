"""Differential transport authorization tests. No requests leave the fake session."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

try:
    from protonlite import _blood
except ImportError:
    _blood = None

if _blood and _blood.available():
    from protonlite_provider.provider import restrict_transport


BASE = "https://mail.proton.me/api/"
ADMIN = ("calendar_admin", "event_edit")


@unittest.skipUnless(
    _blood and _blood.available(), "build the in-tree ProtonLite library"
)
class TransportParity(unittest.TestCase):
    def compare(self, method, route, grants, expected=None, payload=None, base=BASE):
        decisions = []
        for native in (False, True):
            original = Mock(return_value=SimpleNamespace(status_code=200))
            session = SimpleNamespace(request=original)
            with (
                patch.object(_blood, "available", return_value=native),
                patch.object(_blood, "call", wraps=_blood.call) as invoke,
            ):
                restrict_transport(session, grants)
                self.assertFalse(session.trust_env)
                try:
                    session.request(
                        method, base + route, json=payload, allow_redirects=True
                    )
                except PermissionError:
                    original.assert_not_called()
                    decisions.append(False)
                else:
                    original.assert_called_once_with(
                        method, base + route, json=payload, allow_redirects=False
                    )
                    decisions.append(True)
                self.assertEqual(invoke.called, native and base == BASE)
        self.assertEqual(decisions[0], decisions[1])
        if expected is not None:
            self.assertEqual(decisions[1], expected)

    def test_routes(self):
        routes = [
            ("GET", "mail/v4/messages?Page=0", ()),
            ("POST", "auth/v4/refresh", ()),
            ("GET", "mail/v4/filters", ("filters",)),
            ("POST", "mail/v4/filters", ("filters",)),
            ("PUT", "mail/v4/filters/check", ("filters",)),
            ("PUT", "mail/v4/filters/order", ("filters",)),
            ("PUT", "mail/v4/filters/a/enable", ("filters",)),
            ("PUT", "mail/v4/filters/a/disable", ("filters",)),
            ("PUT", "mail/v4/filters/a", ("filters",)),
            ("DELETE", "mail/v4/filters/a", ("filters",)),
            ("PUT", "calendar/v1/user-settings", ADMIN),
            ("PUT", "calendar/v1/a/members/b", ADMIN),
            ("PUT", "calendar/v1/a/members/b/permission", ADMIN),
            ("DELETE", "calendar/v1/a/members/b", ADMIN),
            ("PUT", "calendar/v1/a/invitations/b", ADMIN),
            ("PUT", "calendar/v1/a/invitations/b/accept", ADMIN),
            ("PUT", "calendar/v1/a/invitations/b/reject", ADMIN),
            ("DELETE", "calendar/v1/a/invitations/b", ADMIN),
            ("POST", "calendar/v1/a/members", (*ADMIN, "send")),
            ("PUT", "calendar/v1/a/events/b/attendees/c", ("rsvp",)),
            ("PUT", "contacts/v4/contacts/emails/label", ("groups",)),
            ("PUT", "contacts/v4/contacts/emails/unlabel", ("groups",)),
            ("PUT", "drive/shares/a/links/b/move", ("tree_write",)),
            ("POST", "drive/shares/a/folders/b/delete_multiple", ("tree_write",)),
            ("POST", "core/v4/labels", ("folders",)),
            ("PUT", "core/v4/labels/a", ("groups",)),
            *(
                ("PUT", "mail/v4/messages/" + action, ("organize",))
                for action in ("read", "unread", "label", "unlabel")
            ),
            ("POST", "mail/v4/messages", ("draft",)),
            ("POST", "mail/v4/attachments", ("send",)),
            ("POST", "mail/v4/messages/a_B-0=", ("send",)),
            ("POST", "contacts/v4/contacts", ("contact_create",)),
            ("PUT", "contacts/v4/contacts/a", ("contact_edit",)),
            ("PUT", "drive/shares/a/links/b/rename", ("file_edit",)),
            ("POST", "drive/shares/a/folders/b/trash_multiple", ("file_edit",)),
            ("PUT", "calendar/v1/a/events/sync", ("event_create",)),
            ("PUT", "calendar/v1/a/events/sync", ("event_edit",)),
            ("POST", "drive/shares/a/files", ("upload",)),
            ("POST", "drive/shares/a/folders", ("upload",)),
            ("POST", "drive/blocks", ("upload",)),
            ("PUT", "drive/shares/a/files/b/revisions/c", ("upload",)),
        ]
        all_grants = set().union(*(grants for _, _, grants in routes))
        for method, route, grants in routes:
            with self.subTest(method=method, route=route, grants=grants):
                self.compare(method, route, grants, True)
                for missing in grants:
                    self.compare(method, route, set(grants) - {missing}, False)
                for verb in ("GET", "POST", "PUT", "PATCH", "DELETE"):
                    self.compare(verb, route, all_grants)
                if method != "GET":
                    for suffix in ("/", "?x", "\n"):
                        self.compare(method, route + suffix, all_grants, False)

    def test_payload_constraints(self):
        for label, grant in (("3", "empty_trash"), ("4", "empty_spam")):
            route = "mail/v4/messages/delete"
            for current in (label, "9", "3", "4", int(label), None):
                for ids in ([], ["a"]):
                    payload = {"IDs": ids, "CurrentLabelID": current}
                    self.compare(
                        "PUT", route, (grant,), current == label and bool(ids), payload
                    )
                    self.compare("GET", route, (grant,), False, payload)
                    self.compare("POST", route, (grant, "send"), False, payload)
        for delivery in (None, 0, 123):
            for grants in (("send",), ("schedule",), ("send", "schedule")):
                self.compare(
                    "POST",
                    "mail/v4/messages/a",
                    grants,
                    "send" in grants and (not delivery or "schedule" in grants),
                    {"DeliveryTime": delivery},
                )

    def test_path_boundaries(self):
        for reserved in ("check", "order", "apply"):
            self.compare("DELETE", "mail/v4/filters/" + reserved, ("filters",), False)
        self.compare("PUT", "mail/v4/filters/apply", ("filters",), False)
        self.compare("GET", "mail/v4/filters-extra", (), False)
        for ident in ("", "..", "a/b", "%2f", "é", "a\0", "x" * 513):
            self.compare("PUT", "core/v4/labels/" + ident, ("folders",), False)
        self.compare("PUT", "core/v4/labels/" + "x" * 512, ("folders",), True)
        for base in ("https://mail.proton.me.bad/api/", "http://mail.proton.me/api/"):
            self.compare("GET", "mail/v4/messages", (), False, base=base)

    def test_redaction_and_redirects(self):
        session = SimpleNamespace(
            request=Mock(return_value=SimpleNamespace(status_code=302))
        )
        restrict_transport(session)
        with patch.object(_blood, "call", wraps=_blood.call) as invoke:
            with self.assertRaises(PermissionError):
                session.request(
                    "GET",
                    BASE + "mail/v4/messages?q=secret",
                    headers={"Authorization": "secret"},
                    json={"IDs": ["secret"]},
                )
            self.assertNotIn("secret", repr(invoke.call_args))
