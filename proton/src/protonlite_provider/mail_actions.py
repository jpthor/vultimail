"""Scoped thread search, reply-all and delayed delivery."""

import datetime as dt
import email.utils
import time
from zoneinfo import ZoneInfo

from . import review


def addr(value):
    from .scope import address

    return address(value).casefold()


def page_rows(native, folder, page, limit, **criteria):
    if (
        type(page) is not int
        or not 0 <= page <= 10000
        or type(limit) is not int
        or not 1 <= limit <= 100
    ):
        raise ValueError()
    label = native.reader.label(folder)
    rows = native.client.list_messages(label=label, page=page, limit=limit, **criteria)
    if len(rows) > limit:
        raise ValueError()
    return (
        label,
        [row for row in rows if native.reader.allowed(row, folder, label)],
        len(rows) == limit,
    )


def header(native, folder, row):
    result = {
        "folder": folder,
        "message_id": native.reader.handle(folder, row.id),
        "sender": row.sender.address,
        "to": [c.address for c in row.to],
        "cc": [c.address for c in row.cc],
        "subject": row.subject,
        "time": row.time,
        "unread": row.unread,
        "attachments": row.num_attachments,
    }
    if row.conversation_id:
        result["conversation_id"] = native.reader.handle(
            ("mail-thread",), row.conversation_id
        )
    return result


def search(
    native,
    folder,
    sender,
    recipient,
    subject,
    attachments,
    conversation_id,
    page,
    limit,
):
    if attachments not in ("any", "with", "without") or len(subject) > 400:
        raise ValueError()
    source = addr(sender) if sender else ""
    target = addr(recipient) if recipient else ""
    thread = (
        native.reader.resolve(("mail-thread",), conversation_id)
        if conversation_id
        else ""
    )
    _, rows, more = page_rows(
        native,
        folder,
        page,
        limit,
        sender=source,
        recipient=target,
        subject=subject,
        has_attachments=attachments == "with",
        conversation_id=thread,
    )
    items = []
    for row in rows:
        if source and row.sender.address.casefold() != source:
            continue
        if target and target not in [
            c.address.casefold() for c in row.to + row.cc + row.bcc
        ]:
            continue
        if subject.casefold() not in row.subject.casefold():
            continue
        if thread and row.conversation_id != thread:
            continue
        if attachments != "any" and bool(row.num_attachments) != (
            attachments == "with"
        ):
            continue
        items.append(header(native, folder, row))
    return {"messages": items, "more": more, "page": page}


def conversation(native, conversation_id, folder, page, limit):
    if not conversation_id or folder == "Sent":
        raise ValueError()
    items = []
    more = []
    for name in (folder, "Sent"):
        part = search(native, name, "", "", "", "any", conversation_id, page, limit)
        items.extend(part["messages"])
        if part["more"]:
            more.append(name)
    items.sort(key=lambda item: item["time"], reverse=True)
    return {
        "messages": items,
        "more_in": more,
        "page": page,
        "latest_on_page": {
            f: next((r for r in items if r["folder"] == f), None)
            for f in (folder, "Sent")
        },
    }


def delivery(native, send_at, timezone):
    if not send_at and not timezone:
        return 0
    if "schedule" not in native.policy["grants"] or not send_at or not timezone:
        raise PermissionError()
    # Python 3.10 needs the numeric UTC suffix.
    iso = send_at[:-1] + "+00:00" if send_at.endswith("Z") else send_at
    when = dt.datetime.fromisoformat(iso)
    if (
        when.tzinfo is None
        or when.microsecond
        or when.astimezone(ZoneInfo(timezone)).utcoffset() != when.utcoffset()
    ):
        raise ValueError(
            "Supply a valid local time and UTC offset for the specified zone"
        )
    stamp = int(when.timestamp())
    if stamp < time.time() + 60:
        raise ValueError("Too soon")
    return stamp


def send(
    native,
    sender,
    subject,
    body,
    recipients,
    folder,
    message_id,
    send_at,
    timezone,
    confirmation,
):
    from .provider import field

    if (
        sender not in native.policy["senders"]
        or not body
        or "\x00" in body
        or len(body.encode()) > 100000
    ):
        raise ValueError()
    stamp = delivery(native, send_at, timezone)
    cc = []
    parent = ""
    if message_id:
        if "content" not in native.policy["grants"] or recipients:
            raise PermissionError()
        row = native.reader.message(folder, message_id)
        parent = row.id
        own = {addr(a["Email"]) for a in native.client.addresses()} | {addr(sender)}
        reply = [row.sender.address]
        overrides = [v for k, v in row.headers.items() if k.lower() == "reply-to"]
        if overrides:
            if (
                len(overrides) != 1
                or not isinstance(overrides[0], str)
                or not overrides[0].isprintable()
            ):
                raise ValueError()
            reply = [a for _, a in email.utils.getaddresses(overrides)]
            if not reply or any(not a for a in reply):
                raise ValueError()
        seen = set(own)

        def distinct(values):
            out = []
            for value in values:
                target = addr(value)
                if target not in seen:
                    seen.add(target)
                    out.append(value)
            return out

        recipients = distinct(reply + [c.address for c in row.to])
        cc = distinct([c.address for c in row.cc])
        if not recipients and cc:
            recipients, cc = cc, []
        subject = (
            row.subject
            if row.subject.casefold().startswith("re:")
            else "Re: " + row.subject
        )
    elif not stamp or not isinstance(recipients, list):
        raise ValueError()
    else:
        recipients = list(recipients)
    field(subject)
    if (
        not recipients
        or len(recipients) + len(cc) > 25
        or len({addr(r) for r in recipients}) != len(recipients)
    ):
        raise ValueError()
    details = {
        "sender": sender,
        "to": recipients,
        "cc": cc,
        "subject": subject,
        "body": body,
        "reply_all": bool(parent),
        "message_id": message_id,
        "folder": folder,
        "send_at": send_at,
        "timezone": timezone,
        "delivery_time": stamp,
    }
    preview = review.check(
        native, "reply_all" if parent else "schedule", confirmation, details, parent
    )
    if preview:
        return preview
    native.client.send(
        to=recipients,
        cc=cc,
        subject=subject,
        body=body,
        from_address=sender,
        parent_id=parent,
        reply_all=bool(parent),
        delivery_time=stamp,
    )
    return {"scheduled": bool(stamp), "sent": not stamp, "delivery_time": stamp}
