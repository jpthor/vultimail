"""Review, apply and undo disjoint duplicate merges. The owner retains encrypted snapshots."""

import hashlib
import json
import os
import re
import secrets
import time
from pathlib import Path

from . import review

ROOT = Path("contact-recovery")


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def root(native):
    account = native.policy["user_id"]
    if not account:
        raise PermissionError()
    folder = ROOT / digest(account)
    for path in (ROOT, folder):
        path.mkdir(mode=0o700, exist_ok=True)
        if (
            path.is_symlink()
            or path.stat().st_uid != os.getuid()
            or path.stat().st_mode & 0o077
        ):
            raise PermissionError()
    return folder


def snapshots(native):
    return {
        "snapshots": sorted(
            (
                p.name
                for p in root(native).iterdir()
                if re.fullmatch("[0-9]{10}-[a-f0-9]{32}", p.name)
            ),
            reverse=True,
        )[:100]
    }


def save(native, records):
    from protonlite import contacts

    key = native.client._user_keys()[0]
    name = str(int(time.time())) + "-" + secrets.token_hex(16)
    text = json.dumps(
        ["contact-recovery-v1", native.policy["user_id"], name, records], sort_keys=True
    )
    if len(text) > 8 * 1024 * 1024:
        raise ValueError()
    sealed = json.dumps(
        [contacts._encrypt_to_user(text, key), contacts._detached_sig(text, key)]
    )
    folder = root(native)
    path = folder / name
    with open(path, "x", opener=lambda p, f: os.open(p, f, 0o600)) as f:
        f.write(sealed)
        f.flush()
        os.fsync(f.fileno())
    directory = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    if load(native, name) != records:
        raise ValueError("Snapshot verification failed")
    return name


def load(native, name):
    from protonlite import crypto

    if not re.fullmatch("[0-9]{10}-[a-f0-9]{32}", name):
        raise ValueError()
    path = root(native) / name
    if path.is_symlink() or path.stat().st_size > 18000000:
        raise PermissionError()
    data, signature = json.loads(path.read_text())
    kind, user, stored, records = json.loads(
        crypto.decrypt_token(data, signature, native.client._user_keys())
    )
    if (kind, user, stored) != ("contact-recovery-v1", native.policy["user_id"], name):
        raise PermissionError()
    return records


def contact(native, ident):
    if not re.fullmatch(r"[A-Za-z0-9_=-]{1,512}", ident):
        raise ValueError()
    row = native.client.api.get(f"/contacts/v4/contacts/{ident}")["Contact"]
    if row["ID"] != ident:
        raise ValueError()
    return row


def cards(items):
    return [
        {k: item[k] for k in ("Type", "Data", "Signature")}
        for item in sorted(items, key=lambda c: c["Type"])
    ]


def apply(native, records, name, undo=False):
    results = []
    for r in records:
        key = r["target"]
        status = {"target": native.reader.handle("contacts", key)}
        results.append(status)
        try:
            current = contact(native, key)
            if undo:
                if digest(cards(current["Cards"])) != r["after"]:
                    status["status"] = "conflict"
                    continue
                changes = r["before"]
            else:
                if (
                    digest(current) != r["target_tag"]
                    or digest(contact(native, r["source"])) != r["source_tag"]
                ):
                    status["status"] = "conflict"
                    continue
                changes = r["changes"]
            native.client.api.put(
                f"/contacts/v4/contacts/{key}", json_body={"Cards": changes}
            )
            if cards(contact(native, key)["Cards"]) != cards(changes):
                raise ValueError()
            status["status"] = "restored" if undo else "merged"
        except Exception:  # noqa: BLE001 - remote outcome unknown, never retry a write
            status["status"] = "unconfirmed"
            break
    return {
        "snapshot_id": name,
        "results": results,
        "not_attempted": len(records) - len(results),
        "source_preserved": True,
    }


def merge(native, pairs, confirmation):
    if not isinstance(pairs, list) or not 1 <= len(pairs) <= 10:
        raise ValueError()
    used = set()
    state = []
    proposals = []
    ready = []
    for pair in pairs:
        if set(pair) != {"target", "source"}:
            raise ValueError()
        target, source = [
            native.reader.resolve("contacts", pair[k]) for k in ("target", "source")
        ]
        if target == source or used.intersection([target, source]):
            raise ValueError()
        used.update((target, source))
        current = contact(native, target)
        tags = (digest(current), digest(contact(native, source)))
        proposal = native.client.prepare_merge(
            target, source, *tags, preview=not confirmation
        )
        changes = proposal.pop("cards", None)
        state.append((target, source, *tags))
        proposals.append({**pair, **proposal})
        if changes:
            ready.append(
                {
                    "target": target,
                    "source": source,
                    "target_tag": tags[0],
                    "source_tag": tags[1],
                    "before": cards(current["Cards"]),
                    "after": digest(cards(changes)),
                    "changes": changes,
                    "review": proposal,
                }
            )
    preview = review.check(
        native,
        "contact_batch",
        confirmation,
        {"pairs": proposals, "source_preserved": True},
        state,
    )
    if preview:
        return preview
    if not ready:
        return {"results": [], "unchanged": len(pairs), "source_preserved": True}
    name = save(native, [{k: v for k, v in r.items() if k != "changes"} for r in ready])
    return {**apply(native, ready, name), "unchanged": len(pairs) - len(ready)}


def undo(native, snapshot_id, confirmation):
    records = load(native, snapshot_id)
    items = []
    eligible = []
    for record in records:
        key = record["target"]
        current = cards(contact(native, key)["Cards"])
        status = "conflict"
        if current == record["before"]:
            status = "already_original"
        elif digest(current) == record["after"]:
            status = "restore"
            eligible.append(record)
        items.append(
            {
                "target": native.reader.handle("contacts", key),
                "status": status,
                "target_name": record["review"]["target_name"],
                "remove": record["review"]["added"],
            }
        )
    preview = review.check(
        native,
        "contact_undo",
        confirmation,
        {"snapshot_id": snapshot_id, "items": items},
        records,
    )
    if preview:
        return preview
    return {
        **apply(native, eligible, snapshot_id, True),
        "skipped": [i for i in items if i["status"] != "restore"],
    }
