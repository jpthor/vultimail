"""Non-destructive rule management and bounded historical filing."""

import re

from protonlite._blood import available, call

from . import filters, mail_actions, review


def manage(native, action, filter_id, order, confirmation):
    rows = filters.inventory(native)

    def key(handle):
        return native.reader.resolve("mail-filter", handle)

    def summary(ids):
        return [
            {
                "filter_id": native.reader.handle("mail-filter", i),
                "name": rows[i]["Name"],
                "enabled": bool(rows[i]["Status"]),
            }
            for i in ids
        ]

    if action == "reorder":
        if filter_id or not isinstance(order, list):
            raise ValueError()
        ids = [key(h) for h in order]
        if len(ids) != len(rows) or set(ids) != set(rows) or ids == list(rows):
            raise ValueError()
        data = {"action": action, "before": summary(rows), "after": summary(ids)}
    elif action in ("pause", "resume") and not order:
        selected = key(filter_id)
        if bool(rows[selected]["Status"]) == (action == "resume"):
            raise ValueError()
        data = {
            "action": action,
            "before": filters.describe(native, rows[selected]),
            "enabled": action == "resume",
        }
    else:
        raise ValueError()
    preview = review.check(native, "manage_filter", confirmation, data, rows)
    if preview:
        return preview
    if action == "reorder":
        native.client.api.put(filters.BASE + "/order", json_body={"FilterIDs": ids})
    else:
        suffix = "enable" if action == "resume" else "disable"
        native.client.api.put(f"{filters.BASE}/{selected}/{suffix}")
    return {"updated": True}


def matches(row, field, value):
    if available():
        recipients = (
            [p.address for p in row.to + row.cc + row.bcc]
            if field == "recipient"
            else []
        )
        return call(
            "filter_matches",
            field=field,
            value=value,
            sender=row.sender.address,
            subject=row.subject if field == "subject" else "",
            recipients=recipients,
        )
    source = row.sender.address.casefold()
    value = value.casefold()
    if field == "domain":
        return source.rsplit("@", 1)[-1] == value.removeprefix("*@")
    if field == "sender":
        return source == value
    if field == "subject":
        return value in row.subject.casefold()
    return any(
        person.address.casefold() == value for person in row.to + row.cc + row.bcc
    )


def scan(native, field, value, destination, folder, page, limit):
    test = filters.condition(field, value)
    target = filters.destination_id(native, destination)
    if folder == destination or folder in ("Drafts", "Spam", "Trash", "Sent"):
        raise ValueError()
    rules = filters.inventory(native)
    warnings = []
    for key, row in rules.items():
        if not row["Status"]:
            continue
        script = row.get("Sieve") or ""
        if available():
            overlap = call("filter_overlap", test=test, script=script)
        else:
            same = test.casefold() in script.casefold()
            overlap = {
                "same_condition_possible": same,
                "may_stop": bool(re.search(r"(?i)\bstop\s*;", script)),
                "overlap": "possible" if same else "unknown",
            }
        warnings.append(
            {
                "filter_id": native.reader.handle("mail-filter", key),
                "name": row["Name"],
                "priority": row["Priority"],
                **overlap,
            }
        )
    label, rows, more = mail_actions.page_rows(native, folder, page, limit)
    selected = [
        r
        for r in rows
        if target not in r.labels
        and not {"3", "4", "7", "8"}.intersection(r.labels)
        and matches(r, field, value)
    ]
    if len({r.id for r in selected}) != len(selected):
        raise ValueError()
    entries = [mail_actions.header(native, folder, row) for row in selected]
    result = {
        "field": field,
        "value": value,
        "destination": destination,
        "folder": folder,
        "page": page,
        "limit": limit,
        "count_on_page": len(entries),
        "more": more,
        "messages": entries,
        "enabled_rules_in_order": warnings,
        "scope": "Visible headers on this page only. Other rules and spam tests are not simulated.",
    }
    return result, (label, target, rules, [row.id for row in selected])


def backfill(native, field, value, destination, folder, page, limit, confirmation):
    if limit > 25:
        raise ValueError()
    details, state = scan(native, field, value, destination, folder, page, limit)
    _, target, _, ids = state
    if native.reader.label(destination) != target:
        raise PermissionError()
    if not ids:
        if confirmation:
            raise PermissionError()
        return {**details, "requires_confirmation": False}
    preview = review.check(native, "backfill", confirmation, details, state)
    if preview:
        return preview
    count = native.client.apply_label(target, ids)
    return {
        "requested": len(ids),
        "applied": count,
        "verify_folder": True,
        "complete": count == len(ids),
    }
