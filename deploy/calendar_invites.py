"""Confirmed scheduling in the serialized ProtonLite owner process only."""

import datetime as dt
import hashlib
import json
import re
import secrets
import time

from protonlite import ProtonError, __version__, calendar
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
        "RRULE",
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
        "rrule": _one(card, "RRULE", ""),
        "start": _one(card, "DTSTART"),
        "end": _one(card, "DTEND"),
    }


def _utc(value):
    return value.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _series(card, row, start, end):
    """Do not reinterpret a local recurring series as UTC or move its instances."""
    if _one(card, "RRULE", "") != row.rrule:
        raise ValueError()
    if not row.rrule:
        return
    for name, when in (("DTSTART", start), ("DTEND", end)):
        (line,) = [card.lines[i] for i, key in card.keys.items() if key == name]
        value = calendar.ical_to_datetime(line, strict=True)
        if value.timestamp() != when.timestamp() or getattr(
            value.tzinfo, "key", "UTC"
        ) != (row.start_tz or "UTC"):
            raise ValueError()


def _plan(reader, action, args, sender, recipients, removed):
    alias = args.get("calendar", "default")
    fields = args
    uid = ""
    path = ""
    snapshot = ""
    deleting = action == "delete_event"
    if action == "save_event":
        uid, fields = _parse_ical(args["icalendar"], sender, recipients)
        path = args.get("path", "")
        snapshot = args.get("etag", "")
        if bool(path) != bool(snapshot):
            raise ValueError()
    elif action in ("update_event", "delete_event"):
        path, snapshot = args["event_id"], args["snapshot"]
        if not path or not snapshot:
            raise ValueError()
        reader.event_ref(path)
        alias = reader.lookup[path][0][1]

    if removed and (not path or deleting):
        raise ValueError()
    selected = reader.calendar_id(alias)
    key = ""
    values = {"title": "", "location": "", "description": ""}
    rule = fields.get("rrule", "")
    zone = fields.get("timezone", "")
    timing = fields.get("start") is not None or fields.get("end") is not None
    cancellations = recipients if deleting else removed
    if path:
        key = reader.resolve(("calendar", alias, selected), path)
        content, tag = reader.client.read_ical(selected, key)
        if tag != snapshot:
            raise ValueError()
        old = Card(content, "VEVENT")
        previous = _check_card(old, sender, recipients + removed, existing=True)
        if uid and uid != previous:
            raise ValueError()
        uid = previous
        current = {address.lower() for address in old.values("ATTENDEE")}
        cancelled = {"mailto:" + address.lower() for address in cancellations}
        # Omission alone never removes anyone, and uninvited addresses cannot
        # receive cancellations, even if a caller supplies a complete raw VEVENT.
        if not cancelled <= current or (deleting and current != cancelled):
            raise PermissionError()
        row, tag = reader.client.review_event(selected, key)
        if (
            tag != snapshot
            or row.full_day
            or row.recurrence_id is not None
            or row.exdates
            or row.num_attendees != len(current)
        ):
            raise ValueError()
        values = {name: getattr(row, name) for name in values}
        start, end = [
            dt.datetime.fromtimestamp(t, dt.timezone.utc) for t in (row.start, row.end)
        ]
        _series(old, row, start, end)
        if action == "save_event" and rule != row.rrule:
            raise ValueError()
        rule, zone = row.rrule, row.start_tz
        if rule and timing:
            if provider.event_times(fields) != (start, end):
                raise ValueError()
            timing = False
        if cancellations:
            sequence = _one(old, "SEQUENCE", "0")
            if not re.fullmatch("[0-9]{1,10}", sequence):
                raise ValueError()
            cancel_data = {
                "sequence": int(sequence) + 1,
                "start": _utc(start),
                "end": _utc(end),
            }

    for name in values:
        if fields.get(name) is not None:
            values[name] = fields[name]
        if name == "title" or values[name] != "":
            provider.field(values[name], 4000 if name == "description" else 400)
    if timing or not path:
        start, end = provider.event_times(fields)
    if end.timestamp() <= start.timestamp():
        raise ValueError()
    if rule:
        try:
            calendar.validate_rule(rule, start)
        except ProtonError:
            raise ValueError() from None

    preview = dict(
        action=action,
        calendar=alias,
        sender=sender,
        attendees=recipients,
        start=_utc(start),
        end=_utc(end),
        scope="entire_series" if rule else "single_event",
        **values,
    )
    if uid:
        preview["uid"] = uid
    if rule:
        preview.update(rrule=rule, timezone=zone or "UTC")
    if cancellations:
        preview["cancellation"] = dict(
            cancel_data, recipients=cancellations, delete_event=deleting
        )
    if deleting:
        return (
            selected,
            key,
            preview,
            {"expected_snapshot": snapshot, "organizer": sender},
        )
    changes = {"attendees": recipients, "from_address": sender}
    for name, value in values.items():
        if not path or fields.get(name) is not None:
            changes["summary" if name == "title" else name] = value
    if timing or not path:
        changes.update(start=start, end=end)
    if removed:
        changes["remove_attendees"] = removed
    if path:
        changes["expected_snapshot"] = snapshot
    elif rule:
        changes["rrule"] = rule
    if uid and not path:
        props = [
            ("DTSTART", _utc(start)),
            ("DTEND", _utc(end)),
            ("SEQUENCE", "0"),
            *([("RRULE", rule)] if rule else []),
            ("SUMMARY", changes["summary"]),
            ("LOCATION", changes["location"]),
            ("DESCRIPTION", changes["description"]),
        ]
        changes["source_card"] = Card(calendar.vevent(uid, props), "VEVENT")
    return selected, key, preview, changes


def _cancel_ics(preview):
    """RFC 5546 §3.2.5. Never send changed details or the new guest list to removed guests."""
    cancel = preview["cancellation"]
    props = [
        ("DTSTAMP", _utc(dt.datetime.now(dt.timezone.utc))),
        ("DTSTART", cancel["start"]),
        ("DTEND", cancel["end"]),
        ("SEQUENCE", str(cancel["sequence"])),
        ("ORGANIZER", "mailto:" + preview["sender"]),
        *(("ATTENDEE", "mailto:" + email) for email in cancel["recipients"]),
    ]
    if cancel["delete_event"]:
        props.append(("STATUS", "CANCELLED"))
    return calendar.vevent(preview["uid"], props).replace(
        "BEGIN:VEVENT", "METHOD:CANCEL\r\nBEGIN:VEVENT", 1
    )


def _submit(client, sender, recipients, method, content, title):
    cancelling = method == "CANCEL"
    client.send(
        to=recipients,
        from_address=sender,
        subject="Calendar cancellation" if cancelling else "Invitation: " + title,
        body="Please see the attached calendar cancellation."
        if cancelling
        else "Please see the attached calendar invitation.",
        attachments=[
            {
                "name": "cancel.ics" if cancelling else "invite.ics",
                "mime": "text/calendar; method=" + method,
                "data": content.encode(),
            }
        ],
    )


def schedule(reader, deadline, *, action, fields):
    policy = reader.policy
    if (
        __version__ not in ("0.4.0+jpthor.12.vulti1", "0.4.0+jpthor.12.vulti2", "0.4.0+jpthor.12.vulti3", "0.4.0+jpthor.12.vulti4")
        or fields.get("calendar_identity")
        or action not in ("create_event", "update_event", "save_event", "delete_event")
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
    removed = fields.get("remove_attendees")
    if removed is None:
        removed = []
    if (
        sender not in policy["senders"]
        or not isinstance(recipients, list)
        or not isinstance(removed, list)
        or not 1 <= len(recipients) + len(removed) <= 25
    ):
        raise PermissionError()
    addresses = {scope.address(value).lower() for value in recipients + removed}
    if len(addresses) != len(recipients) + len(removed) or sender.lower() in addresses:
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
    selected, key, preview, changes = _plan(
        reader, action, args, sender, recipients, removed
    )
    # The calendar-refresh installer can update this module separately from
    # the pinned SDK. Never downgrade a series or cancellation to a plain write.
    if __version__ == "0.4.0+jpthor.12.vulti1" and (
        preview.get("rrule") or "cancellation" in preview
    ):
        raise PermissionError()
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
    cancel = _cancel_ics(preview) if "cancellation" in preview else ""
    if action == "delete_event":
        if client.delete_event(selected, key, **changes) is not True:
            raise ValueError()
        reply = {"deleted": True}
    else:
        result = (
            client.update_event(selected, key, **changes)
            if key
            else client.create_event(selected, **changes)
        )
        if not result.get("id"):
            raise ValueError()
        handle = reader.handle(
            ("calendar", preview["calendar"], selected), result["id"]
        )
        reply = {
            "path": handle,
            "event_saved": True,
            "updated" if key else "created": True,
        }

    # A cancellation and a new invitation have different audiences. If a
    # submission fails, report exactly which mail was attempted. Never replay.
    delivery = {}
    if cancel:
        delivery["cancel"] = "pending"
    if action != "delete_event" and recipients:
        delivery["request"] = "pending"
    try:
        if cancel:
            delivery["cancel"] = "unconfirmed"
            _submit(
                client,
                sender,
                preview["cancellation"]["recipients"],
                "CANCEL",
                cancel,
                "",
            )
            delivery["cancel"] = "submitted"
        if "request" in delivery:
            delivery["request"] = "unconfirmed"
            _submit(
                client,
                sender,
                recipients,
                "REQUEST",
                result["invite_ics"],
                preview["title"],
            )
            delivery["request"] = "submitted"
    except (Exception, deadline):  # noqa: BLE001 - the write succeeded, delivery is uncertain
        return dict(
            reply,
            delivery="unconfirmed",
            notifications=delivery,
            warning="Check Sent and the calendar. Do not retry automatically.",
        )
    return dict(reply, delivery="submitted", notifications=delivery)
