"""SimpleLogin transition parity over synthetic HTTP responses. No API traffic."""

import json
import unittest
from unittest.mock import patch

try:
    from protonlite_provider import simplelogin as sl
except ImportError:
    sl = None

TOKEN = "synthetic-secret-not-an-api-key"
ADDRESS = "fixture@example.invalid"
MAILBOX = {"id": 5, "email": ADDRESS, "verified": True, "default": True, "private": 2}
INVENTORY = {"mailboxes": [MAILBOX]}
ALIAS = {"email": ADDRESS, "enabled": True, "id": 4, "note": "雪", "private": 1}
CONTACT = {"contact": ADDRESS, "id": 7, "existed": True, "private": 8}


@unittest.skipUnless(
    sl and getattr(sl, "_blood", None) and sl._blood.available(),
    "build the in-tree ProtonLite library",
)
class NativeAliases(unittest.TestCase):
    def exercise(self, name, inputs, responses):
        client = sl.API(TOKEN)
        before = []
        after = []

        def request(trace):
            def perform(method, path, body=None, **params):
                trace.append((method, path, body, params))
                return responses[len(trace) - 1]

            return perform

        client.request = request(before)
        with patch.object(sl, "_blood", None):
            expected = getattr(client, name)(**inputs)
        client.request = request(after)
        with patch.object(sl._blood, "call", wraps=sl._blood.call) as binding:
            result = getattr(client, name)(**inputs)
        self.assertEqual(result, expected)
        self.assertEqual(after, before)
        self.assertEqual(len(after), len(responses))
        self.assertEqual(binding.call_count, len(after) + 1)
        for item in binding.call_args_list:
            self.assertNotIn(TOKEN, json.dumps(item.kwargs))
            self.assertEqual(item.args, ("alias." + name,))

    def test_all_tools(self):
        cases = [
            ("simplelogin_stats", {}, [dict.fromkeys(sl.STATS, 3)]),
            ("list_aliases", {}, [{"aliases": []}]),
            (
                "list_aliases",
                {"query": 'quoted " ☃', "page": 22},
                [{"aliases": [ALIAS]}],
            ),
            (
                "alias_options",
                {},
                [
                    {
                        "can_create": True,
                        "suffixes": [{"signed_suffix": "signed", "private": 1}],
                    }
                ],
            ),
            ("list_forwarding_mailboxes", {}, [INVENTORY]),
            (
                "list_reverse_aliases",
                {"alias_id": 4, "page": 5},
                [{"contacts": [CONTACT]}],
            ),
            ("create_random_alias", {"note": "line\nbreak"}, [ALIAS]),
            (
                "create_custom_alias",
                {"prefix": "prefix", "signed_suffix": "signed", "mailbox_ids": [5]},
                [INVENTORY, ALIAS],
            ),
            ("set_alias_enabled", {"alias_id": 4, "enabled": True}, [ALIAS]),
            (
                "set_alias_enabled",
                {"alias_id": 4, "enabled": False},
                [ALIAS, {"enabled": False}],
            ),
            ("create_reverse_alias", {"alias_id": 4, "contact": ADDRESS}, [CONTACT]),
            ("add_forwarding_mailbox", {"email": ADDRESS}, [MAILBOX]),
            (
                "set_alias_mailboxes",
                {"alias_id": 4, "mailbox_ids": [5]},
                [INVENTORY, {}, ALIAS],
            ),
            ("set_default_forwarding_mailbox", {"mailbox_id": 5}, [INVENTORY, {}]),
            (
                "delete_alias",
                {"alias_id": 4, "confirm_email": ADDRESS},
                [ALIAS, {"deleted": True}],
            ),
        ]
        self.assertEqual(set(sl.TOOLS), {name for name, _, _ in cases})
        for name, args, replies in cases:
            with self.subTest(name=name):
                self.exercise(name, args, replies)

    def test_invalid_input_or_reply_never_retries_writes(self):
        cases = [
            ("simplelogin_stats", {}, [dict.fromkeys(sl.STATS, -1)]),
            ("list_aliases", {"page": True}, []),
            ("list_aliases", {"page": 2**63}, []),
            (
                "add_forwarding_mailbox",
                {"email": "two@example.org,second@example.org"},
                [],
            ),
            ("create_reverse_alias", {"alias_id": 0, "contact": ADDRESS}, []),
            ("set_alias_mailboxes", {"alias_id": 1, "mailbox_ids": [5, 5]}, []),
            (
                "set_default_forwarding_mailbox",
                {"mailbox_id": 5},
                [{"mailboxes": [dict(MAILBOX, verified=False)]}],
            ),
            (
                "create_custom_alias",
                {"prefix": "x", "signed_suffix": "y", "mailbox_ids": [6]},
                [INVENTORY],
            ),
            (
                "delete_alias",
                {"alias_id": 4, "confirm_email": ADDRESS.upper()},
                [ALIAS],
            ),
            (
                "delete_alias",
                {"alias_id": 4, "confirm_email": ADDRESS},
                [ALIAS, {"deleted": 1}],
            ),
            ("set_alias_enabled", {"alias_id": 4, "enabled": False}, [ALIAS, ALIAS]),
        ]
        for name, params, replies in cases:
            with (
                self.subTest(name=name),
                patch.object(sl.API, "request", side_effect=replies) as req,
            ):
                with self.assertRaises(ValueError):
                    getattr(sl.API(TOKEN), name)(**params)
                self.assertEqual(req.call_count, len(replies))

    def test_never_forward_auth_or_reflections_to_native(self):
        with patch.object(sl._blood, "call", wraps=sl._blood.call) as binding:
            with self.assertRaises(ValueError):
                sl.API(TOKEN).list_aliases(query=TOKEN)
            self.assertFalse(binding.called)
            with (
                patch.object(
                    sl.API, "request", return_value={"aliases": [{"note": TOKEN}]}
                ),
                self.assertRaises(ValueError),
            ):
                sl.API(TOKEN).list_aliases()
            self.assertEqual(binding.call_count, 1)
            self.assertNotIn(TOKEN, json.dumps(binding.call_args.kwargs))
