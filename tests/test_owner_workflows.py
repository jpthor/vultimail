"""Offline provider tests with ephemeral identities, no account or network access."""

import base64
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

try:
    import protonlite
except ModuleNotFoundError:
    protonlite = None
else:
    import pgpy
    from pgpy.constants import (
        CompressionAlgorithm,
        HashAlgorithm,
        KeyFlags,
        PubKeyAlgorithm,
        SymmetricKeyAlgorithm,
    )
    from protonlite import contacts, crypto, send
    from protonlite_provider import cleanup
    from protonlite_provider.provider import ProtonProvider


def fixture_key():
    key = pgpy.PGPKey.new(PubKeyAlgorithm.RSAEncryptOrSign, 2048)
    key.add_uid(
        pgpy.PGPUID.new("Fixture"),
        usage={KeyFlags.Sign, KeyFlags.EncryptCommunications, KeyFlags.EncryptStorage},
        hashes=[HashAlgorithm.SHA256],
        ciphers=[SymmetricKeyAlgorithm.AES256],
        compression=[CompressionAlgorithm.Uncompressed],
    )
    return crypto.KeyBundle("fixture", str(key), b""), str(key.pubkey)


@unittest.skipUnless(protonlite, "Requires the isolated owner environment")
class Workflows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.owner, cls.public = fixture_key()
        cls.guest, cls.guest_public = fixture_key()

    def setUp(self):
        self.api = Mock()
        self.client = protonlite.ProtonMail(self.api)
        self.client._user_keys = Mock(return_value=[self.owner])
        self.reader = ProtonProvider(
            self.client,
            {
                "user_id": "fixture",
                "services": ["contacts", "calendar"],
                "grants": [
                    "contact_edit",
                    "contact_details",
                    "event_edit",
                    "calendar_admin",
                    "send",
                ],
                "senders": ["owner@example.org"],
                "calendar_id": "cal",
            },
        )
        self.call = self.reader.dispatch
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        scope = patch.object(cleanup, "ROOT", Path(self.root.name) / "recovery")
        scope.start()
        self.addCleanup(scope.stop)

    def contacts(self):
        def make(key, tel):
            header = f"BEGIN:VCARD\r\nVERSION:4.0\r\nUID:{key}\r\n"
            cards = contacts.make_cards(
                header + "FN:Test\r\nEMAIL:test@example.org\r\nEND:VCARD",
                header + "TEL:" + tel + "\r\nEND:VCARD",
                self.owner,
            )
            return {"ID": key, "Cards": cards}

        records = {"a": make("a", "04 1234 5678"), "b": make("b", "+971 55 000 0000")}

        def get(path):
            return {"Contact": copy.deepcopy(records[path.split("/")[-1]])}

        def put(path, json_body):
            records[path.split("/")[-1]]["Cards"] = json_body["Cards"]

        self.api.get.side_effect = get
        self.api.put.side_effect = put
        handles = [self.reader.handle("contacts", k) for k in records]
        return records, {"pairs": [{"target": handles[0], "source": handles[1]}]}

    def merge(self, args):
        preview = self.call("merge_contact_batch", args)
        self.assertEqual(preview["pairs"][0]["added"], ["TEL:+971 55 000 0000"])
        self.api.put.assert_not_called()
        result = self.call(
            "merge_contact_batch", dict(args, confirmation=preview["confirmation"])
        )
        self.assertEqual(result["results"][0]["status"], "merged")
        self.assertEqual(
            self.call("list_contact_snapshots", {})["snapshots"],
            [result["snapshot_id"]],
        )
        return {"snapshot_id": result["snapshot_id"]}

    def test_merge_snapshot_and_exact_restore(self):
        rows, args = self.contacts()
        original = copy.deepcopy(rows)
        undo = self.merge(args)
        self.assertEqual(rows["b"], original["b"])
        card = crypto.decrypt_text(
            rows["a"]["Cards"][1]["Data"], [self.owner], textual=True
        )
        for value in ["04 1234 5678", "+971 55 000 0000"]:
            self.assertIn("TEL:" + value, card)
        path = next(Path(self.root.name).rglob(undo["snapshot_id"]))
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("test@example.org", path.read_text())
        self.assertNotIn("+971", path.read_text())
        token = self.call("undo_contact_batch", undo)["confirmation"]
        self.call("undo_contact_batch", dict(undo, confirmation=token))
        self.assertEqual(rows, original)
        with self.assertRaises(PermissionError):
            self.call("undo_contact_batch", dict(undo, confirmation=token))
        self.reader.policy["user_id"] = "other"
        self.assertEqual(self.call("list_contact_snapshots", {})["snapshots"], [])

    def test_undo_skips_changed_targets(self):
        rows, args = self.contacts()
        undo = self.merge(args)
        rows["a"]["Cards"][0]["Data"] += "edited"
        review = self.call("undo_contact_batch", undo)
        self.assertEqual(review["items"][0]["status"], "conflict")
        result = self.call(
            "undo_contact_batch", dict(undo, confirmation=review["confirmation"])
        )
        self.assertEqual(len(result["skipped"]), 1)
        self.api.put.assert_called_once()

    def test_stale_pair_overlap_and_failed_snapshot_block_writes(self):
        rows, args = self.contacts()
        with self.assertRaises(ValueError):
            self.call("merge_contact_batch", {"pairs": args["pairs"] * 2})
        token = self.call("merge_contact_batch", args)["confirmation"]
        rows["a"]["ModifyTime"] = 100
        with self.assertRaises(PermissionError):
            self.call("merge_contact_batch", dict(args, confirmation=token))
        token = self.call("merge_contact_batch", args)["confirmation"]
        with (
            patch.object(cleanup, "load", return_value=[]),
            self.assertRaises(ValueError),
        ):
            self.call("merge_contact_batch", dict(args, confirmation=token))
        self.api.put.assert_not_called()

    def test_invitation_signature_and_acceptance_round_trip(self):
        owner = "owner@example.org"
        guest = "guest@example.org"
        self.client.addresses = Mock(return_value=[{"ID": "addr", "Email": owner}])
        self.client._keys_for_address = Mock(return_value=[self.owner])
        self.client._recipient_public_key = Mock(return_value=self.guest_public)
        member = {
            "ID": "member",
            "AddressID": "addr",
            "Email": owner,
            "Permissions": 127,
            "Name": "Home",
            "Color": "#223344",
        }
        self.client.list_calendars = Mock(
            return_value=[{"ID": "cal", "Owner": {"Email": owner}, "Members": [member]}]
        )
        original = "fixture-passphrase"
        armoured = contacts._encrypt_to_user(original, self.owner)
        part = {
            "MemberID": "member",
            "Passphrase": armoured,
            "Signature": contacts._detached_sig(original, self.owner),
        }
        mapping = {
            "/calendar/v1/user-settings": {
                "CalendarUserSettings": {"DefaultCalendarID": "cal"}
            },
            "/calendar/v1/cal/members/all": {"Members": [member]},
            "/calendar/v1/cal/invitations": {"Invitations": []},
            "/calendar/v1/cal/bootstrap": {"Passphrase": {"MemberPassphrases": [part]}},
        }
        self.api.get.side_effect = mapping.__getitem__
        args = {
            "calendar": "default",
            "recipient": guest,
            "access": "edit",
            "action": "invite",
        }
        preview = self.call("manage_calendar_share", args)
        self.api.post.assert_not_called()
        self.call(
            "manage_calendar_share", dict(args, confirmation=preview["confirmation"])
        )
        sent = self.api.post.call_args.kwargs["json_body"]
        self.assertEqual(sent["Members"][0]["Permissions"], 112)
        wrapped = base64.b64decode(sent["Members"][0]["PassphraseKeyPacket"])
        encrypted = send._take(
            bytes(pgpy.PGPMessage.from_blob(armoured)), (send.TAG_SEIPD,)
        )
        packet = str(pgpy.PGPMessage.from_blob(wrapped + encrypted))
        invite = {
            "CalendarID": "cal",
            "CalendarInvitationID": "inv",
            "Calendar": {"SenderEmail": owner, "Name": "Home"},
            "Email": guest,
            "Status": 0,
            "Permissions": 112,
            "Passphrase": packet,
            "Signature": sent["Signature"],
        }
        mapping["/calendar/v1/invitations"] = {"Invitations": [invite]}
        self.client.addresses.return_value = [{"ID": "guestaddress", "Email": guest}]
        self.client._keys_for_address.return_value = [self.guest]
        self.client._recipient_public_key.return_value = self.public
        self.reader.policy["user_id"] = "guest"
        row = self.call("list_calendar_shares", {})["invitations"][0]
        self.assertNotIn("Passphrase", str(row))
        respond = {"invitation_id": row["invitation_id"], "action": "accept"}
        invite["Signature"] = contacts._detached_sig(original, self.owner)
        with self.assertRaises(ValueError):
            self.call("respond_calendar_share", respond)
        self.api.put.assert_not_called()
        invite["Signature"] = sent["Signature"]
        token = self.call("respond_calendar_share", respond)["confirmation"]
        result = self.call("respond_calendar_share", dict(respond, confirmation=token))
        self.assertTrue(result["refresh_calendar_selection"])
        self.assertEqual(
            self.api.put.call_args.args[0],
            "/calendar/v1/cal/invitations/guestaddress/accept",
        )
        signed = self.api.put.call_args.kwargs["json_body"]["Signature"]
        self.assertEqual(
            crypto.decrypt_token(packet, signed, [self.guest]), original.encode()
        )

    def test_header_search_sdk_mapping(self):
        self.api.get.return_value = {
            "Messages": [
                {
                    "ID": "id",
                    "ConversationID": "thread",
                    "ToList": [{"Address": "a@example.org"}],
                    "CCList": [{"Address": "b@example.org"}],
                }
            ]
        }
        row = self.client.list_messages(
            sender="x@example.org",
            recipient="a@example.org",
            conversation_id="thread",
            has_attachments=True,
        )[0]
        self.assertEqual(row.to[0].address, "a@example.org")
        self.assertEqual(row.cc[0].address, "b@example.org")
        params = self.api.get.call_args.kwargs["params"]
        self.assertEqual(params["ConversationID"], "thread")
        self.assertEqual(params["Attachments"], 1)
