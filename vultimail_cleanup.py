"""Private, review-first normalization and duplicate detection through local MCP."""

import argparse
import asyncio
import json
import logging
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

sys.path.insert(0, str(Path(__file__).resolve().parent))
from phone_regions import card_data, digest, region
from vultimail_backup import contacts, private_file, scopes, write_new


def require(condition):
    if not condition:
        raise ValueError("Review or account changed")


def plan(records, countries, binding):
    cards = {}
    skipped = 0
    duplicates = set()
    for handle, text in records.items():
        try:
            card = card_data(text, countries)
        except ValueError:
            skipped += 1
            continue
        uid = card["uid"]
        if uid in cards:
            duplicates.add(uid)
        cards[uid] = (handle, card)
    for uid in duplicates:
        del cards[uid]
    entries = []
    by_key = defaultdict(list)
    unresolved = []

    def ref(card):
        return {key: card[key] for key in ("uid", "name", "fingerprint")}

    for uid, (_, card) in sorted(cards.items()):
        if card["changes"]:
            entries.append(
                {"kind": "phones", "target": ref(card), "changes": card["changes"]}
            )
        if card["issues"]:
            unresolved.append({"name": card["name"], "numbers": card["issues"]})
        for key in card["keys"]:
            by_key[key].append(uid)
    pairs = defaultdict(list)
    for key, members in sorted(by_key.items()):
        if len(members) < 2:
            continue
        # A shared office number can have hundreds of contacts. Never build all pairs.
        target = min(members, key=lambda m: (-len(cards[m][1]["transferable"]), m))
        for source in members:
            if source != target:
                pairs[target, source].append(list(key))
    for (target, source), evidence in sorted(pairs.items()):
        a, b = cards[target][1], cards[source][1]
        entries.append(
            {
                "kind": "merge",
                "target": ref(a),
                "source": ref(b),
                "matches": evidence,
                "target_fields": a["transferable"],
                "source_fields": b["transferable"],
            }
        )
    for i, entry in enumerate(entries, 1):
        entry["id"] = i
    return {
        "version": 1,
        "account": binding["contacts"],
        "countries": sorted(countries),
        "records": len(records),
        "skipped": skipped,
        "blocked_uids": len(duplicates),
        "entries": entries,
        "unresolved": unresolved,
    }, cards


def dump(report):
    return json.dumps(report, ensure_ascii=True, sort_keys=True, indent=2) + "\n"


def selection(report, selected):
    rows = report["entries"]
    if selected == "phones":
        chosen = [r for r in rows if r["kind"] == "phones"]
    else:
        ids = [int(i) for i in selected.split(",")]
        chosen = [r for r in rows if r["id"] in ids]
        require(len(ids) == len(chosen))
    used = set()
    require(chosen)
    for row in chosen:
        for name in ("target", "source"):
            if name in row:
                uid = row[name]["uid"]
                require(uid not in used)
                used.add(uid)
    return chosen


async def apply(call, chosen, cards, countries):
    # Preflight every selected contact before the first write. Recheck snapshots
    # on submission. A failed write is never automatically retried.
    reviewed = {}
    for entry in chosen:
        for name in ("target", "source"):
            if name not in entry:
                continue
            uid = entry[name]["uid"]
            path, expected = cards[uid]
            record = await call("read_contact", path=path)
            require(record["path"] == path and record["etag"])
            require(digest(record["content"]) == expected["fingerprint"])
            reviewed[uid] = (path, record["etag"])
    for row in chosen:
        print(f"Applying item {row['id']}", flush=True)
        target = row["target"]["uid"]
        path, etag = reviewed[target]
        if row["kind"] == "phones":
            result = await call(
                "save_contact", path=path, etag=etag, vcard=cards[target][1]["content"]
            )
            require(result.get("path") == path)
            check = await call("read_contact", path=path)
            verify = card_data(check["content"], countries)
            require(
                verify["uid"] == target
                and all(c["after"] in verify["transferable"] for c in row["changes"])
            )
        else:
            source, source_etag = reviewed[row["source"]["uid"]]
            result = await call(
                "merge_contacts",
                target=path,
                target_etag=etag,
                source=source,
                source_etag=source_etag,
            )
            require(
                result.get("source_preserved") is True
                and type(result.get("updated")) is bool
            )
        print(f"Completed item {row['id']}", flush=True)


async def cleanup(call, args):
    binding = await scopes(call, args.account, [])
    if args.command == "apply":
        with private_file(args.file) as stream:
            text = stream.read(64 * 1024 * 1024 + 1).decode()
        require(len(text) <= 64 * 1024 * 1024 and digest(text) == args.approve)
        approved = json.loads(text)
        require(approved["account"] == binding["contacts"])
        countries = {region(c) for c in approved["countries"]}
    else:
        countries = set(args.regions)
    records = await contacts(call, binding, with_handles=True)
    report, cards = plan(records, countries, binding)
    if args.command == "review":
        result = dump(report)
        write_new(args.file, result.encode())
        print(
            f"{len(records)} contacts, {dict(Counter(r['kind'] for r in report['entries']))}, "
            f"{len(report['unresolved'])} with unresolved numbers. No writes."
        )
        print("Review privately. SHA-256", digest(result))
        return
    require(report == approved)
    await apply(call, selection(report, args.select), cards, countries)


async def connect(args):
    required = {
        "check_contact_account",
        "list_contact_records",
        "read_contact",
        "capabilities",
    }
    if args.command == "apply":
        required.update({"save_contact", "merge_contacts"})
    params = StdioServerParameters(command="/usr/local/bin/vultimail-mcp")
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()
        require(required <= {tool.name for tool in (await session.list_tools()).tools})

        async def call(name, **kwargs):
            require(name in required)
            response = await session.call_tool(name, kwargs)
            require(
                not response.isError and isinstance(response.structuredContent, dict)
            )
            return response.structuredContent

        caps = await call("capabilities", check_services=True)
        require(
            caps["backend"] == "protonlite"
            and caps["status"]["contacts"] == "connected"
            and caps["read_only"] is False
            and "contact_details" in caps["grants"]
        )
        if args.command == "apply":
            require("contact_edit" in caps["grants"])
        await cleanup(call, args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for action in ("review", "apply"):
        sub = commands.add_parser(action)
        sub.add_argument("file", type=Path)
        sub.add_argument("--account", required=True)
        if action == "review":
            sub.add_argument("--regions", type=region, required=True, nargs="+")
        else:
            sub.add_argument("--approve", required=True)
            sub.add_argument(
                "--select",
                required=True,
                help="Explicit comma-separated review IDs, or phones",
            )
    args = parser.parse_args()
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    try:
        asyncio.run(connect(args))
    except Exception:  # noqa: BLE001 - never show provider or contact data
        raise SystemExit(
            "Cleanup stopped. Check the connector, review file, account and selected IDs. Inspect any prior writes before a fresh review."
        ) from None


if __name__ == "__main__":
    main()
