"""Confirmed scheduling in the serialized ProtonLite owner process only."""

import datetime as dt
import hashlib
import json
import re
import secrets
import time

from protonlite import __version__, calendar
from protonlite.cardedit import Card
from protonlite_provider import provider, scope


def _one(card, name, default=None):
    values = card.values(name)
    if not values and default is not None:
        return default
    (value,) = values
    return value


def _check_card(card, sender, recipients, existing=False):
    uid = _one(card, "UID")
    if not re.fullmatch(r"[a-zA-Z0-9@._+-]{1,255}", uid):
        raise ValueError()
    if set(card.keys.values()) & {
        "RRULE",
        "EXRULE",
        "RDATE",
        "EXDATE",
        "RECURRENCE-ID",
        "DURATION",
        "STATUS",
    }:
        raise ValueError()
    if (existing or card.values("ORGANIZER")) and _one(
        card, "ORGANIZER"
    ).lower() != "mailto:" + sender.lower():
        raise PermissionError()
    addresses = [value.lower() for value in card.values("ATTENDEE")]
    wanted = {"mailto:" + address.lower() for address in recipients}
    if len(addresses) != len(set(addresses)) or set(addresses) - wanted:
        raise PermissionError()
    return uid


def _parse_ical(content, sender, recipients):
    """Only consume explicitly supported fields. Never forward caller-provided ICS."""
    card = Card(content, "VEVENT")
    uid = _check_card(card, sender, recipients)
    permitted = {
        "UID",
        "DTSTAMP",
        "DTSTART",
        "DTEND",
        "SEQUENCE",
        "ORGANIZER",
        "ATTENDEE",
        "SUMMARY",
        "LOCATION",
        "DESCRIPTION",
    }
    if set(card.keys.values()) - permitted or any(
        line.upper().startswith(("METHOD:", "BEGIN:VALARM")) for line in card.lines
    ):
        raise ValueError()
    for i, key in card.keys.items():
        if key not in {"ATTENDEE", "ORGANIZER"} and not card.lines[
            i
        ].upper().startswith(key + ":"):
            raise ValueError()
    return uid, {
        "title": calendar._unescape(_one(card, "SUMMARY")),
        "location": calendar._unescape(_one(card, "LOCATION", "")),
        "description": calendar._unescape(_one(card, "DESCRIPTION", "")),
        "start": _one(card, "DTSTART"),
        "end": _one(card, "DTEND"),
    }


def _plan(reader, action, args, sender, recipients):
    alias = args.get("calendar", "default")
    fields = args
    uid = ""
    path = ""
    snapshot = ""
    if action == "save_event":
        uid, fields = _parse_ical(args["icalendar"], sender, recipients)
        path = args.get("path", "")
        snapshot = args.get("etag", "")
        if bool(path) != bool(snapshot):
            raise ValueError()
    elif action == "update_event":
        path, snapshot = args["event_id"], args["snapshot"]
        if not path or not snapshot:
            raise ValueError()
        reader.event_ref(path)
        alias = reader.lookup[path][0][1]

    selected = reader.calendar_id(alias)
    key = ""
    values = {"title": "", "location": "", "description": ""}
    if path:
        key = reader.resolve(("calendar", alias, selected), path)
        content, tag = reader.client.read_ical(selected, key)
        if tag != snapshot:
            raise ValueError()
        old = Card(content, "VEVENT")
        previous = _check_card(old, sender, recipients, existing=True)
        if uid and uid != previous:
            raise ValueError()
        uid = previous
        row, tag = reader.client.review_event(selected, key)
        if (
            tag != snapshot
            or row.full_day
            or row.rrule
            or row.recurrence_id is not None
            or row.exdates
            or row.num_attendees != len(old.values("ATTENDEE"))
        ):
            raise ValueError()
        values = {name: getattr(row, name) for name in values}
        start, end = [
            dt.datetime.fromtimestamp(t, dt.timezone.utc) for t in (row.start, row.end)
        ]

    for name in values:
        if fields.get(name) is not None:
            values[name] = fields[name]
        if name == "title" or values[name] != "":
            provider.field(values[name], 4000 if name == "description" else 400)
    timing = fields.get("start") is not None or fields.get("end") is not None
    if timing or not path:
        start, end = provider.event_times(fields)
    if end <= start:
        raise ValueError()

    def utc(value):
        return value.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    preview = dict(
        action=action,
        calendar=alias,
        sender=sender,
        attendees=recipients,
        start=utc(start),
        end=utc(end),
        **values,
    )
    if uid:
        preview["uid"] = uid
    changes = {"attendees": recipients, "from_address": sender}
    for name, value in values.items():
        if not path or fields.get(name) is not None:
            changes["summary" if name == "title" else name] = value
    if timing or not path:
        changes.update(start=start, end=end)
    if path:
        changes["expected_snapshot"] = snapshot
    elif uid:
        props = [
            ("DTSTART", utc(start)),
            ("DTEND", utc(end)),
            ("SEQUENCE", "0"),
            ("SUMMARY", changes["summary"]),
            ("LOCATION", changes["location"]),
            ("DESCRIPTION", changes["description"]),
        ]
        changes["source_card"] = Card(calendar.vevent(uid, props), "VEVENT")
    return selected, key, preview, changes


def schedule(reader, deadline, *, action, fields):
    policy = reader.policy
    if (
        __version__ != "0.4.0+jpthor.12.vulti1"
        or action not in ("create_event", "update_event", "save_event")
        or not scope.enabled(policy, action)
        or not scope.enabled(policy, "send_email")
        or (
            action == "save_event"
            and not fields.get("path")
            and not scope.enabled(policy, "create_event")
        )
    ):
        raise PermissionError()
    sender = scope.address(fields["sender"])
    recipients = fields["attendees"]
    if (
        sender not in policy["senders"]
        or not isinstance(recipients, list)
        or not 1 <= len(recipients) <= 25
        or fields.get("rrule")
    ):
        raise PermissionError()
    addresses = {scope.address(value).lower() for value in recipients}
    if len(addresses) != len(recipients) or sender.lower() in addresses:
        raise ValueError()
    if reader.client.sending_address(sender)["Email"].lower() != sender.lower():
        raise PermissionError()

    # One server, one enrolled account. No approval survives an adapter restart.
    pending = vars(reader).setdefault("_invitation_previews", {})
    args = fields.copy()
    confirmation = args.pop("confirmation", "")
    approved = pending.pop(confirmation, None)
    if confirmation and not approved:
        raise PermissionError()
    selected, key, preview, changes = _plan(reader, action, args, sender, recipients)
    bound = json.dumps([selected, key, preview, args], sort_keys=True).encode()
    digest = hashlib.sha256(bound).digest()
    if not confirmation:
        token = secrets.token_urlsafe(24)
        if len(pending) >= 32:
            pending.pop(next(iter(pending)))
        pending[token] = (time.monotonic() + 300, digest)
        return {
            "requires_confirmation": True,
            "confirmation": token,
            "expires_in": 300,
            "preview": preview,
        }
    if time.monotonic() >= approved[0] or digest != approved[1]:
        raise PermissionError()

    client = reader.client
    if key:
        result = client.update_event(selected, key, **changes)
    else:
        result = client.create_event(selected, **changes)
    if not result.get("id"):
        raise ValueError()
    handle = reader.handle(("calendar", preview["calendar"], selected), result["id"])
    reply = {"path": handle, "event_saved": True, "updated" if key else "created": True}
    try:
        client.send(
            to=recipients,
            from_address=sender,
            subject="Invitation: " + preview["title"],
            body="Please see the attached calendar invitation.",
            attachments=[
                {
                    "name": "invite.ics",
                    "mime": "text/calendar; method=REQUEST",
                    "data": result["invite_ics"].encode(),
                }
            ],
        )
    except (Exception, deadline):  # noqa: BLE001 - the write succeeded, delivery is uncertain
        return dict(
            reply,
            delivery="unconfirmed",
            warning="Check Sent and the calendar. Do not retry automatically.",
        )
    return dict(reply, delivery="submitted")
