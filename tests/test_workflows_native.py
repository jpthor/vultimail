"""Compare pure Blood workflow decisions with synthetic provider inputs."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

try:
    from protonlite import _blood
except ImportError:
    _blood = None

if _blood and _blood.available():
    from protonlite_provider import cleanup, mail_actions

ME = "me@example.invalid"
OTHER = "friend@example.invalid"


def header(folder="INBOX", stamp=5):
    return {
        "folder": folder,
        "message_id": f"item-{stamp}",
        "sender": OTHER,
        "to": [ME],
        "cc": [OTHER.upper(), "copy@example.invalid"],
        "bcc": ["hidden@example.invalid"],
        "subject": "Straße",
        "time": stamp,
        "unread": True,
        "attachments": 1,
        "conversation_id": "thread",
    }


def row(h):
    return SimpleNamespace(
        id=h["message_id"],
        time=h["time"],
        sender=SimpleNamespace(address=h["sender"]),
        subject=h["subject"],
        unread=h["unread"],
        num_attachments=h["attachments"],
        conversation_id=h["conversation_id"],
        headers={},
        **{k: [SimpleNamespace(address=a) for a in h[k]] for k in ("to", "cc", "bcc")},
    )


@unittest.skipUnless(
    _blood and _blood.available(), "build the in-tree ProtonLite library"
)
class WorkflowParity(unittest.TestCase):
    def setUp(self):
        native = self.native = Mock()
        native.reader.resolve.side_effect = native.reader.handle.side_effect = (
            lambda _, key: key
        )
        native.reader.label.side_effect = lambda name: name
        native.reader.allowed.return_value = True
        native.policy = {"senders": [ME], "grants": ["send", "schedule", "content"]}
        native.client.addresses.return_value = [{"Email": ME}]

    def test_search(self):
        h = header()
        self.native.client.list_messages.return_value = [row(h)]
        query = {
            "folder": "INBOX",
            "sender": OTHER.upper(),
            "recipient": h["bcc"][0],
            "subject": "STRASSE",
            "attachments": "with",
            "conversation_id": "thread",
            "page": 2,
            "limit": 1,
        }
        for change in ({}, {"subject": "unrelated"}, {"attachments": "without"}):
            args = query | change
            expected = mail_actions.search(self.native, **args)
            actual = _blood.call("workflow.search", **args, rows=[h], raw_count=1)
            self.assertEqual(expected, actual)
            self.assertNotIn(h["bcc"][0], repr(actual))

    def test_thread(self):
        rows = [header(), header(stamp=1)]
        sent = [header("Sent", 8), header("Sent", 5)]
        self.native.client.list_messages.side_effect = [
            [row(h) for h in group] for group in (rows, sent)
        ]
        args = {"folder": "INBOX", "conversation_id": "thread", "page": 2, "limit": 2}
        expected = mail_actions.conversation(self.native, **args)
        self.assertEqual(
            _blood.call(
                "workflow.thread",
                **args,
                rows=rows,
                sent=sent,
                raw_count=2,
                sent_count=2,
            ),
            expected,
        )
        with self.assertRaises(ValueError):
            _blood.call(
                "workflow.thread",
                **args,
                rows=rows,
                sent=rows,
                raw_count=2,
                sent_count=2,
            )

    def preview(self, scheduled):
        h = header()
        self.native.reader.message.return_value = row(h)
        args = {
            "sender": ME,
            "body": "fixture",
            "folder": "INBOX",
            "message_id": "" if scheduled else h["message_id"],
            "subject": h["subject"],
            "send_at": "2032-01-01T00:00:00Z" if scheduled else "",
            "timezone": "UTC" if scheduled else "",
            "recipients": [OTHER] if scheduled else [],
        }
        with (
            patch.object(mail_actions.review, "check", side_effect=lambda *a: a[3]),
            patch.object(mail_actions.time, "time", return_value=100),
        ):
            expected = mail_actions.send(self.native, **args, confirmation="")
        request = {
            **args,
            **self.native.policy,
            "own": [ME],
            "now_ms": 100_000,
            "zone_offset_seconds": 0,
            "reply": [] if scheduled else [OTHER],
            "to": [] if scheduled else h["to"],
            "cc": [] if scheduled else h["cc"],
        }
        self.assertEqual(expected, _blood.call("workflow.send_preview", **request))
        self.native.client.send.assert_not_called()
        return request

    def test_reply_and_schedule(self):
        reply = self.preview(False)
        schedule = self.preview(True)
        for request in (
            reply | {"grants": ["send"]},
            reply | {"body": "a\x00b"},
            reply | {"sender": OTHER},
            schedule | {"recipients": [OTHER, OTHER.upper()]},
            schedule | {"zone_offset_seconds": 3600},
            schedule | {"grants": ["send"]},
            schedule | {"now_ms": 1956528000000},
        ):
            with self.assertRaises(ValueError):
                _blood.call("workflow.send_preview", **request)

    def test_contact_inventory_and_pairs(self):
        names = [f"1700000000-{i:032x}" for i in range(110)] + [
            "bad",
            "1700000000-" + "A" * 32,
        ]
        directory = Mock()
        directory.iterdir.return_value = [SimpleNamespace(name=n) for n in names]
        with patch.object(cleanup, "root", return_value=directory):
            self.assertEqual(
                cleanup.snapshots(self.native),
                _blood.call("workflow.snapshots", names=names),
            )
        pair = {"target": "a", "source": "b"}
        self.assertEqual([pair], _blood.call("workflow.contacts_pairs", pairs=[pair]))
        for pairs in (
            [],
            [pair, pair],
            [pair | {"delete": True}],
            [{"target": "a", "source": "a"}],
        ):
            with self.assertRaises(ValueError):
                _blood.call("workflow.contacts_pairs", pairs=pairs)

    def test_undo_and_stop(self):
        snapshot = "1700000000-" + "a" * 32
        item = {
            "target": "abc",
            "target_name": ["Name"],
            "added": ["TEL:+123 456"],
            "original": False,
            "matches_after": True,
        }
        preview = _blood.call(
            "workflow.contacts_undo", items=[item], snapshot_id=snapshot
        )
        self.assertEqual(
            preview["items"][0],
            {
                "target": "abc",
                "target_name": ["Name"],
                "remove": ["TEL:+123 456"],
                "status": "restore",
            },
        )
        req = {
            "approved": True,
            "snapshot_verified": True,
            "target_fresh": True,
            "source_fresh": False,
            "failed": False,
            "readback_matches": False,
        }
        state = {
            "count": 2,
            "completed": 0,
            "pending": False,
            "stopped": False,
            "undo": True,
        }
        pending = _blood.call("workflow.contacts_step", state=state, **req)
        self.assertEqual(pending["action"], "update_target")
        result = _blood.call("workflow.contacts_step", state=pending["state"], **req)
        self.assertEqual(result["action"], "unconfirmed")
        self.assertEqual(result["not_attempted"], 1)
        with self.assertRaises(ValueError):
            _blood.call("workflow.contacts_step", state=result["state"], **req)

    def test_contact_merge(self):
        from protonlite import ProtonMail, contacts

        def card(uid, text):
            return f"BEGIN:VCARD\r\nVERSION:4.0\r\nUID:{uid}\r\n{text}\r\nEND:VCARD"

        data = {
            "target_public": card("a", "FN:A\r\nEMAIL:a@example.invalid"),
            "source_public": card(
                "b", "FN:B\r\nEMAIL:A@example.invalid\r\nEMAIL:b@example.invalid"
            ),
            "target_private": card("a", "item1.TEL:+1 (555) 1234"),
            "source_private": card(
                "b", 'group.TEL;TYPE="home:mobile":000 0123\r\ngroup.X-ABLabel:Home'
            ),
        }
        api = Mock()
        api.get.return_value = {"Contact": {}}
        client = ProtonMail(api)
        client._user_keys = Mock(return_value=[object()])
        with (
            patch("protonlite.client._check_snapshot"),
            patch.object(
                contacts,
                "edit_cards",
                side_effect=[
                    (data[f"{k}_public"], data[f"{k}_private"])
                    for k in ("source", "target")
                ],
            ),
            patch.object(
                contacts,
                "make_cards",
                side_effect=lambda public, private, _: (public, private),
            ),
        ):
            expected = client.prepare_merge("a", "b", "first", "second")
        public, private = expected.pop("cards")
        self.assertEqual(
            expected, _blood.call("workflow.contacts_merge", **data, preview=True)
        )
        self.assertEqual(
            expected | {"public": public, "private": private},
            _blood.call("workflow.contacts_merge", **data, preview=False),
        )
        for bad in (
            card("a", "FN:B"),
            card("b", "KIND:group"),
            card("b", "TEL:123"),
            "BEGIN:VCARD",
        ):
            with self.assertRaises(ValueError):
                _blood.call(
                    "workflow.contacts_merge",
                    **(data | {"source_public": bad}),
                    preview=False,
                )
