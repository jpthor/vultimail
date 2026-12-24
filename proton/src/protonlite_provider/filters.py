"""Reviewed, structured Proton Mail rules. No arbitrary script submission."""

import hashlib
import hmac
import json
import re
import secrets
import time

from protonlite._blood import available, call

BASE = "/mail/v4/filters"
TTL = 300
# Version 2 rules should respect the account's spam threshold. Restrict all
# interpolated strings below, including names supplied by the labels API.
HEADER = """require ["fileinto", "environment", "variables", "relational", "comparator-i;ascii-numeric", "spamtest", "include"];
if allof (environment :matches "vnd.proton.spam-threshold" "*",
          spamtest :value "ge" :comparator "i;ascii-numeric" "${1}") {
    return;
}
"""


def literal(value, limit):
    if available():
        return call("filter_literal", value=value, limit=limit)
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= limit
        or value != value.strip()
        or not value.isprintable()
        or "${" in value
    ):
        raise ValueError("Invalid filter text")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def condition(field, value):
    if available():
        return call("filter_condition", field=field, value=value)
    quoted = literal(value, 254)
    if field == "subject":
        return 'header :contains "Subject" ' + quoted
    if field == "domain":
        # Treat *@example.org as an exact sender domain, never a suffix.
        domain = value.removeprefix("*@")
        target = 'address :domain :is "From" '
        quoted = literal(domain, 253)
    elif field in ("sender", "recipient"):
        local, domain = value.split("@")
        if not re.fullmatch(r"[a-zA-Z0-9._%+'-]{1,64}", local):
            raise ValueError("Use an exact email address")
        target = (
            'address :is "From" '
            if field == "sender"
            else 'address :is ["To", "Cc", "Bcc"] '
        )
    else:
        raise ValueError("Unknown condition")
    if not re.fullmatch(
        r"(?i)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?",
        domain,
    ):
        raise ValueError("Use a complete domain")
    return target + quoted


def destination_id(native, destination):
    # Proton fileinto resolves a name, not a folder ID. Refuse ambiguity
    # across types and system mailboxes and bind the resolved ID to approval.
    kind, name = destination.split("/", 1)
    literal(name, 100)
    if (
        kind not in ("Folders", "Labels")
        or "/" in name
        or "\\" in name
        or name.casefold()
        in {
            "inbox",
            "trash",
            "sent",
            "spam",
            "archive",
            "drafts",
            "all mail",
            "allmail",
            "starred",
        }
    ):
        raise ValueError("Use an existing custom folder or label")
    labels = native.labels()
    if available():
        return call("filter_destination", destination=destination, labels=labels)
    matches = [k for k in labels if k.split("/", 1)[1].casefold() == name.casefold()]
    if matches != [destination]:
        raise ValueError("Missing or ambiguous destination")
    return labels[destination]


def inventory(native):
    rows = native.client.api.get(BASE)["Filters"]
    if not isinstance(rows, list):
        raise TypeError("Invalid filter inventory")
    if available():
        return call("filter_inventory", rows=rows)
    items = {}
    for row in rows:
        key = row["ID"]
        if (
            not isinstance(key, str)
            or not re.fullmatch(r"[A-Za-z0-9_=-]{1,512}", key)
            or key.lower() in {"check", "order", "apply"}
            or key in items
            or not isinstance(row["Name"], str)
            or type(row["Priority"]) is not int
            or type(row["Status"]) is not int
            or row["Status"] not in (0, 1)
        ):
            raise ValueError("Invalid filter inventory")
        items[key] = row
    return dict(sorted(items.items(), key=lambda pair: pair[1]["Priority"]))


def describe(native, row):
    return {
        "filter_id": native.reader.handle("mail-filter", row["ID"]),
        "name": row["Name"],
        "enabled": bool(row["Status"]),
        "priority": row["Priority"],
        "version": row.get("Version"),
        "simple": row.get("Simple"),
        "sieve": row.get("Sieve"),
        "tree": row.get("Tree")
        if not (row.get("Simple") or row.get("Sieve"))
        else None,
    }


def listing(native, offset, limit):
    if (
        type(offset) is not int
        or type(limit) is not int
        or offset < 0
        or not 1 <= limit <= 50
    ):
        raise ValueError()
    rows = list(inventory(native).values())
    return {
        "filters": [describe(native, row) for row in rows[offset : offset + limit]],
        "total": len(rows),
        "more": offset + limit < len(rows),
    }


def change(native, filter_id, confirmation, rule=None):
    # The adapter serializes operations and is scoped to a single account.
    # Consume even on mismatch or uncertain delivery. Never replay a write.
    previous = native.previews.pop("mail-filter", None)
    account = native.policy.get("user_id")
    if (
        not account
        or not isinstance(filter_id, str)
        or not isinstance(confirmation, str)
    ):
        raise PermissionError()
    if confirmation and (
        not previous
        or time.monotonic() >= previous[0]
        or not hmac.compare_digest(confirmation, previous[1])
    ):
        raise PermissionError()
    rows = inventory(native)
    key = native.reader.resolve("mail-filter", filter_id) if filter_id else ""
    current = describe(native, rows[key]) if key else None
    action = "delete" if rule is None else ("replace" if key else "create")
    review = {"action": action, "before": current}
    target = ""
    payload = None
    if rule is None:
        if not key:
            raise ValueError()
    else:
        name, field, value, destination, enabled = rule
        literal(name, 100)
        if type(enabled) is not bool or any(
            row["Name"].casefold() == name.casefold() and i != key
            for i, row in rows.items()
        ):
            raise ValueError("Invalid status or duplicate filter name")
        if available():
            compiled = call(
                "filter_rule",
                name=name,
                field=field,
                value=value,
                destination=destination,
                enabled=enabled,
            )
            target = destination_id(native, destination)
            payload = compiled["payload"]
            review["after"] = compiled["after"]
        else:
            test = condition(field, value)
            target = destination_id(native, destination)
            leaf = literal(destination.split("/", 1)[1], 100)
            script = HEADER + f"if {test} {{\n    fileinto {leaf};\n}}\n"
            payload = {
                "Name": name,
                "Status": int(enabled),
                "Version": 2,
                "Sieve": script,
            }
            review["after"] = {
                "name": name,
                "field": field,
                "value": value,
                "destination": destination,
                "enabled": enabled,
                "sieve": script,
            }
    state = json.dumps([account, rows, key, target, review], sort_keys=True).encode()
    snapshot = hashlib.sha256(state).digest()
    if not confirmation:
        token = secrets.token_hex(32)
        native.previews["mail-filter"] = (time.monotonic() + TTL, token, snapshot)
        return dict(
            review, requires_confirmation=True, confirmation=token, expires_in=TTL
        )
    if snapshot != previous[2] or time.monotonic() >= previous[0]:
        raise PermissionError("Filter or destination changed")
    api = native.client.api
    if payload is None:
        api.delete(f"{BASE}/{key}")
        return {"deleted": True}
    check = api.put(
        BASE + "/check", json_body={"Version": 2, "Sieve": payload["Sieve"]}
    )
    if check.get("Issues", []) != [] or time.monotonic() >= previous[0]:
        raise ValueError("Sieve check failed or review expired")
    if key:
        result = api.put(f"{BASE}/{key}", json_body=payload)
    else:
        result = api.post(BASE, json_body=dict(payload, ID=""))
    saved = result["Filter"]
    if key and saved["ID"] != key:
        raise ValueError("Unexpected saved filter")
    return {"saved": True, "filter": describe(native, saved)}
