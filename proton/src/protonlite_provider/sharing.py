"""Reviewed Proton calendar preferences and member access."""

import base64
import hashlib
import re
import time
from protonlite import _blood

from . import review

BASE = "/calendar/v1"
ACCESS = {"view": 96, "edit": 112}
CONTEXT = "calendar.sharing.invite"


def ident(key):
    if _blood.available():
        return _blood.call("provider.handle", value=key)
    if not re.fullmatch(r"[A-Za-z0-9_=-]{1,512}", key):
        raise ValueError()
    return key


def one(rows):
    (row,) = rows
    return row


def permissions(bits):
    if _blood.available():
        return _blood.call("provider.permissions", bits=bits)
    if type(bits) is not int or bits < 0:
        raise ValueError()
    return {
        "can_edit": bool(bits & 16),
        "can_read": bool(bits & 32),
        "can_manage": bool(bits & 7),
        "permissions": bits,
    }


def member_record(m):
    return {"email": m["Email"], **permissions(m["Permissions"])}


def invite_record(row):
    expiry = row.get("ExpirationTime") or 0
    status = {0: "pending", 1: "accepted", 2: "rejected"}[row["Status"]]
    if status == "pending" and expiry and expiry <= time.time():
        status = "expired"
    return {**member_record(row), "status": status, "expires": expiry}


def inspect(native, alias):
    client = native.client
    key = ident(
        native.policy["calendar_id"]
        if alias == "default"
        else native.policy["calendars"][alias]
    )
    cal = one(c for c in client.list_calendars() if c["ID"] == key)
    mine = {a["ID"]: a["Email"].casefold() for a in client.addresses()}
    member = one(
        m for m in cal["Members"] if mine.get(m["AddressID"]) == m["Email"].casefold()
    )
    owner = cal["Owner"]["Email"]
    own = owner.casefold() == member["Email"].casefold() and bool(
        member["Permissions"] & 3
    )
    default = client.api.get(BASE + "/user-settings")["CalendarUserSettings"][
        "DefaultCalendarID"
    ]
    details = {
        "calendar": alias,
        "owner": owner,
        "is_owner": own,
        "proton_default": key == default,
        "connector_default": alias == "default",
        "name": member["Name"],
        "colour": member["Color"],
        "self": member_record(member),
        "status": "owned" if own else "accepted",
        "members": None,
        "invitations": None,
    }
    members = []
    invites = []
    if own:
        members = client.api.get(f"{BASE}/{key}/members/all")["Members"]
        invites = client.api.get(f"{BASE}/{key}/invitations")["Invitations"]
        details["members"] = [
            {**member_record(m), "status": "accepted"} for m in members
        ]
        details["invitations"] = [invite_record(i) for i in invites]
    return details, (key, member, members, invites, default)


def preferences(native, alias, action, value, confirmation):
    details, state = inspect(native, alias)
    key, member, _, _, _ = state
    if (
        action == "default"
        and not value
        and details["is_owner"]
        and details["self"]["can_edit"]
    ):
        path = BASE + "/user-settings"
        changes = {"DefaultCalendarID": key}
    else:
        path = f"{BASE}/{key}/members/{ident(member['ID'])}"
        if action == "colour" and re.fullmatch(r"#?[a-fA-F0-9]{6}", value):
            value = "#" + value.lstrip("#").upper()
            changes = {"Color": value}
        elif (
            action == "name"
            and value.isprintable()
            and value.strip() == value
            and 1 <= len(value) <= 50
        ):
            changes = {"Name": value}
        else:
            raise ValueError()
    preview = review.check(
        native,
        "calendar_preferences",
        confirmation,
        {"before": details, "action": action, "value": value},
        state,
    )
    if preview:
        return preview
    native.client.api.put(path, json_body=changes)
    return {"updated": True, "calendar": alias, "action": action, "check_again": True}


def session_key(message, bundles):
    import pgpy
    from protonlite import calendar, send
    from protonlite.errors import ProtonError

    blob = bytes(pgpy.PGPMessage.from_blob(message))
    for tag, packet in send.split_packets(blob):
        if tag != send.TAG_PKESK:
            continue
        for bundle in bundles:
            try:
                key = calendar.recover_session_key(
                    base64.b64encode(packet).decode(), bundle
                )
            except ProtonError:
                continue
            if len(key) != 32:
                raise ValueError()
            return key
    raise PermissionError()


def sign_context(key_data, signer):
    # PGPy's high-level notation option cannot mark a notation as critical.
    # Build the same hashed subpacket explicitly, then let PGPy sign it.
    import pgpy
    from pgpy.constants import HashAlgorithm, NotationDataFlags, SignatureType
    from protonlite import crypto

    with crypto.unlocked(signer) as key:
        signature = pgpy.PGPSignature.new(
            SignatureType.BinaryDocument,
            key.key_algorithm,
            HashAlgorithm.SHA256,
            key.fingerprint.keyid,
        )
        packets = signature._signature.subpackets
        packets.addnew(
            "NotationData",
            hashed=True,
            flags=NotationDataFlags.HumanReadable,
            name="context@proton.ch",
            value=CONTEXT,
        )
        packets["h_NotationData"][0].header.critical = True
        return str(key._sign(key_data, signature))


def verify_context(data, signature, public):
    import pgpy

    sig = pgpy.PGPSignature.from_blob(signature)
    notation = one(sig._signature.subpackets["h_NotationData"])
    if (
        notation.name != "context@proton.ch"
        or notation.value != CONTEXT
        or not notation.header.critical
        or not pgpy.PGPKey.from_blob(public)[0].verify(data, sig)
    ):
        raise PermissionError()


def invitation(client, key, member, recipient, public, level):
    from protonlite import crypto, send

    bootstrap = client.api.get(f"{BASE}/{key}/bootstrap")
    item = one(
        i
        for i in bootstrap["Passphrase"]["MemberPassphrases"]
        if i["MemberID"] == member["ID"]
    )
    bundles = client._keys_for_address(member["AddressID"])
    crypto.decrypt_token(item["Passphrase"], item["Signature"], bundles)
    secret = session_key(item["Passphrase"], bundles)
    return {
        "AddressID": member["AddressID"],
        "Signature": sign_context(secret, bundles[0]),
        "Members": [
            {
                "Email": recipient,
                "Permissions": ACCESS[level],
                "PassphraseKeyPacket": send.key_packet_for(secret, public),
            }
        ],
    }


def share(native, alias, recipient, action, level, confirmation):
    from .scope import address

    recipient = address(recipient).casefold()
    details, state = inspect(native, alias)
    key, member, members, invites, _ = state
    client = native.client
    if not details["is_owner"] or recipient in {
        a["Email"].casefold() for a in client.addresses()
    }:
        raise PermissionError()
    accepted = [m for m in members if m["Email"].casefold() == recipient]
    pending = [
        i
        for i in invites
        if i["Email"].casefold() == recipient
        and invite_record(i)["status"] == "pending"
    ]
    public = ""
    if action == "invite":
        if (
            accepted
            or pending
            or level not in ACCESS
            or "send" not in native.policy["grants"]
            or member["Email"] not in native.policy["senders"]
        ):
            raise PermissionError()
        public = client._recipient_public_key(recipient)
        if not public:
            raise PermissionError()
    elif action in ("change", "revoke"):
        if (action == "revoke" and level) or (
            action == "change" and level not in ACCESS
        ):
            raise ValueError()
        existing = one(accepted + pending)
        if existing["Permissions"] & 7:
            raise PermissionError()
        path = f"{BASE}/{key}/" + (
            "members/" + ident(existing["ID"])
            if accepted
            else "invitations/" + ident(existing["CalendarInvitationID"])
        )
    else:
        raise ValueError()
    request = {
        "calendar": alias,
        "name": details["name"],
        "owner": details["owner"],
        "action": action,
        "recipient": recipient,
        "access": level,
        "before": [member_record(i) for i in accepted + pending],
        "sends_invitation": action == "invite",
        "recipient_key_sha256": hashlib.sha256(public.encode()).hexdigest()
        if public
        else "",
    }
    preview = review.check(native, "calendar_share", confirmation, request, state)
    if preview:
        return preview
    if action == "invite":
        payload = invitation(client, key, member, recipient, public, level)
        client.api.post(f"{BASE}/{key}/members", json_body=payload)
    elif action == "revoke":
        client.api.delete(path)
    else:
        client.api.put(
            path + ("/permission" if accepted else ""),
            json_body={"Permissions": ACCESS[level]},
        )
    return {"submitted": True, "action": action, "check_again": True}


def incoming(native):
    rows = native.client.api.get(BASE + "/invitations")["Invitations"]
    return [
        (
            i,
            {
                "invitation_id": native.reader.handle(
                    "calendar-invite", i["CalendarInvitationID"]
                ),
                "owner": i["Calendar"]["SenderEmail"],
                "name": i["Calendar"]["Name"],
                **invite_record(i),
            },
        )
        for i in rows
    ]


def respond(native, invitation_id, action, confirmation):
    from .scope import address

    item, details = one(
        (r, d) for r, d in incoming(native) if d["invitation_id"] == invitation_id
    )
    if action not in ("accept", "reject") or details["status"] != "pending":
        raise PermissionError()
    client = native.client
    mine = one(
        a
        for a in client.addresses()
        if a["Email"].casefold() == item["Email"].casefold()
    )
    addr = ident(mine["ID"])
    path = f"{BASE}/{ident(item['CalendarID'])}/invitations/{addr}/{action}"
    if action == "accept":
        public = client._recipient_public_key(address(details["owner"]))
        if not public:
            raise PermissionError()
        bundles = client._keys_for_address(addr)
        secret = session_key(item["Passphrase"], bundles)
        verify_context(secret, item["Signature"], public)
        details["verified_sender_key_sha256"] = hashlib.sha256(
            public.encode()
        ).hexdigest()
    preview = review.check(
        native,
        "respond_share",
        confirmation,
        {"invitation": details, "action": action},
        item,
        addr,
    )
    if preview:
        return preview
    if action == "accept":
        import pgpy
        from protonlite import calendar, crypto

        with crypto.unlocked(bundles[0]) as key:
            text = key.decrypt(pgpy.PGPMessage.from_blob(item["Passphrase"])).message
        if not isinstance(text, str) or not text:
            raise ValueError()
        data = {"Signature": calendar.detached_signature(text, bundles[0])}
        client.api.put(path, json_body=data)
    else:
        client.api.put(path)
    return {"submitted": True, "refresh_calendar_selection": action == "accept"}
