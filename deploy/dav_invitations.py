"""Opt-in family invitations. Only the owner adapter has mail and the signing key."""

import contextlib
import json
import os
import re
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import providers

CONFIG = Path("dav-invitations.json")
DATABASE = Path("dav-invitations.sqlite")
TTL = 86400
SUBJECT = "Join family contacts and calendars"


def settings(reader):
    config = json.loads(CONFIG.read_text())
    sender = providers.address(config["sender"])
    origin = config["origin"]
    url = urlsplit(origin)
    if (
        "send" not in reader.policy.get("grants", [])
        or sender not in reader.policy.get("senders", [])
        or "INBOX" not in reader.policy.get("folders", ["INBOX"])
        or not reader.policy.get("user_id")
        or not re.fullmatch(r"https://[A-Za-z0-9.-]+(:[0-9]{1,5})?", origin)
        or not url.hostname
        or url.port == 0
    ):
        raise PermissionError()
    return sender, origin


def header(row, name):
    values = [v for k, v in row.headers.items() if k.lower() == name]
    if not values:
        return ""
    if len(values) != 1:
        raise ValueError()
    value = values[0]
    if isinstance(value, list) and len(value) == 1:
        value = value[0]
    if not isinstance(value, str) or not value.strip():
        raise ValueError()
    return value.strip()


def reference(value):
    # A single direct reply only. Never accept a subject, quote or References
    # chain as evidence. Some clients omit the brackets in parsed headers.
    match = re.fullmatch(r"(<)?([^<>\s@]{1,400}@[^<>\s@]{1,255})(?(1)>)", value)
    return match[2] if match else None


def direct_reply(row, sender, recipient, original, issued, now):
    if not (
        issued <= row.time <= now + 60
        and row.sender.address.lower() == recipient.lower()
        and [c.address.lower() for c in row.to] == [sender.lower()]
        and not row.cc
    ):
        return False
    try:
        return (
            reference(header(row, "in-reply-to")) == original
            and header(row, "auto-submitted").lower() in {"", "no"}
            and header(row, "precedence").lower()
            not in {"bulk", "list", "junk", "auto_reply"}
            and header(row, "return-path") != "<>"
            and not any(
                header(row, k)
                for k in (
                    "list-id",
                    "x-autoreply",
                    "x-autorespond",
                    "x-auto-response-suppress",
                    "resent-from",
                    "resent-sender",
                    "resent-to",
                )
            )
        )
    except (ValueError, AttributeError):
        return False


def setup(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS issuer (id INTEGER PRIMARY KEY, secret BLOB NOT NULL)"
    )
    db.execute("""CREATE TABLE IF NOT EXISTS invites (
        owner TEXT, sender TEXT, origin TEXT, address TEXT COLLATE NOCASE,
        issued INTEGER, sent_id TEXT, proof TEXT,
        PRIMARY KEY(owner, sender, origin, address))""")
    row = db.execute("SELECT secret FROM issuer WHERE id=1").fetchone()
    if row:
        return Ed25519PrivateKey.from_private_bytes(row[0])
    key = Ed25519PrivateKey.generate()
    with db:
        db.execute("INSERT INTO issuer VALUES(1,?)", (key.private_bytes_raw(),))
    return key


def dispatch(reader, operation, args):
    if not CONFIG.exists():
        if operation == "dav_invitation_info":
            return {"enabled": False}
        raise PermissionError()
    sender, origin = settings(reader)
    args = dict(args)
    if args.pop("sender") != sender:
        raise PermissionError()
    body = (
        "You're invited to sync your Proton contacts and calendars with your iPhone "
        "or Android phone. Changes you make on your phone appear in Proton and vice versa.\n\n"
        "1. Reply to this email to accept the invitation. Any reply within 24 hours "
        "counts. To decline, ignore this email.\n\n"
        "2. Connect your Proton account so the family sync server can read and "
        "update your contacts and the calendars you choose.\n"
        f"{origin}/\n\n"
        "You'll need the family administrator's help to finish setup privately. "
        "The site never asks for your Proton password. Never email passwords or codes."
    )
    with contextlib.closing(sqlite3.connect(DATABASE)) as db:
        os.chmod(DATABASE, 0o600)
        key = setup(db)
        if operation == "dav_invitation_info" and not args:
            return {
                "origin": origin,
                "sender": sender,
                "subject": SUBJECT,
                "body": body,
                "enabled": True,
                "public_key": key.public_key().public_bytes_raw().hex(),
            }
        now = int(time.time())
        if operation == "invite_dav_member" and set(args) == {"address"}:
            address = providers.address(args["address"])
            if address.lower() == sender.lower() or not re.fullmatch(
                r"[A-Za-z0-9_.+-]+@[A-Za-z0-9.-]+", address
            ):
                raise ValueError()
            reply = None
        elif operation == "verify_dav_reply" and set(args) == {"message_id"}:
            # Use the source attached to the search handle. Never retry the
            # same handle against another folder or grant access by its name.
            token = args["message_id"]
            folder, _ = reader.lookup[token]
            if folder != "INBOX" and not (
                folder == "Folders/bot" and "folders" in reader.policy["grants"]
            ):
                raise PermissionError()
            reply = reader.message(folder, token, decrypt=False)
            address = reply.sender.address
        else:
            raise PermissionError()
        scope = (reader.policy["user_id"], sender, origin, address)
        where = " WHERE owner=? AND sender=? AND origin=? AND address=?"
        row = db.execute(
            "SELECT issued,sent_id,proof,address FROM invites" + where, scope
        ).fetchone()
        if reply is None:
            if row and row[0] + TTL > now:
                return {
                    "sent": False,
                    "status": "already_invited",
                    "expires": row[0] + TTL,
                }
            # Reserve first. An interrupted or uncertain send must not be replayed.
            with db:
                db.execute("DELETE FROM invites WHERE issued <= ?", (now - TTL,))
                db.execute(
                    "INSERT INTO invites VALUES(?,?,?,?,?,NULL,NULL)", (*scope, now)
                )
            sent = reader.client.send(
                to=[address], from_address=sender, subject=SUBJECT, body=body
            )
            if not sent.id:
                raise ValueError()
            with db:
                db.execute("UPDATE invites SET sent_id=?" + where, (sent.id, *scope))
            return {"sent": True, "expires": now + TTL}
        if not row or row[0] > now or row[0] + TTL <= now or not row[1]:
            return {"verified": False}
        issued, sent_id, proof, address = row
        original = reader.client.read_message(sent_id, decrypt=False)
        ref = reference(header(original, "message-id"))
        if (
            not ref
            or original.id != sent_id
            or original.sender.address.lower() != sender.lower()
            or [c.address.lower() for c in original.to] != [address.lower()]
            or not direct_reply(reply, sender, address, ref, issued, now)
        ):
            return {"verified": False}
        if proof is None:
            payload = json.dumps(
                ["vultidav-join-v1", origin, sender, address, issued],
                separators=(",", ":"),
            ).encode()
            proof = payload.hex() + "." + key.sign(payload).hex()
            with db:
                db.execute("UPDATE invites SET proof=?" + where, (proof, *scope))
    # Only this configured HTTPS origin can receive the signed receipt.
    # A retry presents the same proof and cannot create a second account.
    return deliver(origin, proof)


def deliver(origin, proof):
    import requests

    with requests.Session() as session:
        session.trust_env = False
        with session.post(
            origin + "/family/join",
            data=proof.encode("ascii"),
            timeout=10,
            allow_redirects=False,
            stream=True,
            headers={"Content-Type": "application/octet-stream"},
        ) as response:
            if response.status_code != 200:
                raise PermissionError()
            label = response.raw.read(65).decode("ascii")
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", label):
        raise ValueError()
    return {"verified": True, "account": label}
