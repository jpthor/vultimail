"""Private, encrypted snapshots of selected ProtonLite contacts and calendars."""

import argparse
import asyncio
import datetime as dt
import fcntl
import hashlib
import json
import logging
import os
import re
import stat
from collections import Counter, defaultdict
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

MAGIC = b"VultiMail backup 1\n"
MAX_SIZE = 256 * 1024 * 1024
UTC = dt.timezone.utc


def require(ok):
    if not ok:
        raise ValueError("Backup consistency check failed")


def write_new(path, data):
    """Publish only a complete, private file. Never replace an existing path."""
    import tempfile

    with tempfile.NamedTemporaryFile(dir=path.parent) as pending:
        pending.write(data)
        pending.flush()
        os.fsync(pending.fileno())
        os.link(pending.name, path)


def private_file(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        st = os.fstat(fd)
        require(
            stat.S_ISREG(st.st_mode)
            and st.st_uid == os.getuid()
            and not st.st_mode & 0o077
        )
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def cipher(path):
    with private_file(path) as stream:
        key = stream.read(33)
    require(len(key) == 32)
    return AESGCM(key)


def encode(value):
    return json.dumps(
        value, separators=(",", ":"), sort_keys=True, ensure_ascii=False
    ).encode()


def store(path, aes, snapshot):
    nonce = os.urandom(12)
    plain = encode(snapshot)
    require(len(plain) + len(MAGIC) + len(nonce) + 16 <= MAX_SIZE)
    write_new(path, MAGIC + nonce + aes.encrypt(nonce, plain, MAGIC))


def load(stream, aes):
    encoded = stream.read(MAX_SIZE + 1)
    require(len(encoded) <= MAX_SIZE and encoded.startswith(MAGIC))
    body = encoded[len(MAGIC) :]
    return json.loads(aes.decrypt(body[:12], body[12:], MAGIC)), hashlib.sha256(
        encoded
    ).hexdigest()


def alias(name):
    return bool(re.fullmatch(r"default|calendar-[1-9][0-9]*", name))


def identity(value):
    require(re.fullmatch("[0-9a-f]{64}", value))
    return value


def date_range(start, end):
    today = dt.datetime.now(UTC).date()
    if start is None and end is None:
        start = today - dt.timedelta(days=90)
        end = today + dt.timedelta(days=365)
    require(start is not None and end is not None and start < end)
    return [start.isoformat(), end.isoformat()]


async def scopes(call, account, calendars):
    binding = {}
    if account:
        result = await call("check_contact_account", address=account)
        require(result["matches"] is True)
        binding["contacts"] = identity(result["account_identity"])
    if calendars:
        result = await call("list_calendars")
        require(result["connected"] is True and result["selected_only"] is True)
        owner = identity(result["account_identity"])
        require(binding.get("contacts", owner) == owner)
        binding["owner"] = owner
        for name in calendars:
            require(alias(name) and name in result["calendars"])
            binding[name] = identity(result["identities"][name])
        require(len({binding[name] for name in calendars}) == len(calendars))
    return binding


async def read_item(call, name, handle, binding):
    if name == "contacts":
        record = await call("read_contact", path=handle)
    else:
        record = await call("read_event", path=handle, calendar_identity=binding[name])
    require(record["path"] == handle and record["etag"])
    require(isinstance(record["content"], str) and record["content"])
    return record["content"]


async def contact_index(call):
    handles = {}
    total = None
    for page in range(2001):
        result = await call("list_contact_records", page=page)
        if total is None:
            total = result["total"]
        require(type(total) is int and total >= 0 and total == result["total"])
        for row in result["items"]:
            key = row["contact_id"]
            require(key and key not in handles)
            handles[key] = None
        if result["more"] is False:
            require(len(handles) == total)
            return handles
        require(result["more"] is True and result["items"] and len(handles) < total)
    raise ValueError("Contact inventory too large")


async def contacts(call, binding, *, with_handles=False):
    # Export can omit phone-only records or include multiple rows per contact.
    records = await contact_index(call)
    for page in range((len(records) + 49) // 50):
        result = await call("list_contact_records", page=page, export=True)
        for row in result["items"]:
            key, text = row["contact_id"], row["content"]
            require(isinstance(text, str) and text and records[key] in (None, text))
            records[key] = text
        if len(result["items"]) < 50:
            break
    for key, text in records.items():
        if text is None:
            records[key] = await read_item(call, "contacts", key, binding)
    require(records.keys() == (await contact_index(call)).keys())
    return records if with_handles else list(records.values())


async def event_index(call, name, binding, dates):
    lo, hi = map(dt.date.fromisoformat, dates)
    require(lo < hi)
    handles = {}
    while lo < hi:
        stop = lo + dt.timedelta(days=min(31, (hi - lo).days))
        offset = 0
        while True:
            require(offset <= 10000)
            result = await call(
                "list_events",
                calendar=name,
                calendar_identity=binding[name],
                start=lo.strftime("%Y%m%dT000000Z"),
                end=stop.strftime("%Y%m%dT000000Z"),
                limit=50,
                offset=offset,
            )
            for row in result["items"]:
                key = row["event_id"]
                require(key)
                handles[key] = None
            if result["more"] is False:
                break
            require(result["more"] is True and result["items"])
            offset += len(result["items"])
        lo = stop
    return handles


async def capture(call, account, calendars, dates, expected=None):
    binding = await scopes(call, account, calendars)
    require(expected is None or expected == binding)
    snapshot = {
        "started": dt.datetime.now(UTC).isoformat(),
        "binding": binding,
        "dates": dates,
        "records": {},
    }
    if account:
        snapshot["records"]["contacts"] = await contacts(call, binding)
    for name in calendars:
        index = await event_index(call, name, binding, dates)
        snapshot["records"][name] = [
            await read_item(call, name, key, binding) for key in index
        ]
        require(index == await event_index(call, name, binding, dates))
    require(await scopes(call, account, calendars) == binding)
    snapshot["finished"] = dt.datetime.now(UTC).isoformat()
    return snapshot


def rows(snapshot):
    index = 0
    for name, records in sorted(snapshot["records"].items()):
        require(name == "contacts" or alias(name))
        for content in records:
            index += 1
            yield index, name, content


def properties(name, content):
    """Read only UID and restore exclusions. Never reserialize archived content."""
    component = "VCARD" if name == "contacts" else "VEVENT"
    stack = []
    found = False
    fields = defaultdict(list)
    for line in re.sub(r"\r?\n[ \t]", "", content).splitlines():
        if not line:
            continue
        # A quoted parameter may itself contain a colon, e.g. an address URI.
        quoted = False
        for i, ch in enumerate(line):
            if ch == '"':
                quoted = not quoted
            elif ch == ":" and not quoted:
                break
        else:
            raise ValueError("Invalid property")
        key = line[:i].split(";", 1)[0].split(".")[-1].upper()
        value = line[i + 1 :]
        if key == "BEGIN":
            stack.append(value.upper())
            if stack[-1] == component:
                require(not found)
                found = True
            elif stack[-1] != "VCALENDAR":
                fields["nested"].append(stack[-1])
        elif key == "END":
            require(stack and stack.pop() == value.upper())
        elif key == "METHOD" or (stack and stack[-1] == component):
            fields[key].append(value)
    require(not stack and found and len(fields["UID"]) == 1 and fields["UID"][0])
    return fields


def restorable(name, fields):
    if name == "contacts":
        return bool(
            fields["FN"]
            and fields["VERSION"] in (["4.0"], ["3.0"])
            and not fields["nested"]
        )
    blocked = {
        "ATTENDEE",
        "RECURRENCE-ID",
        "EXDATE",
        "RDATE",
        "METHOD",
        "RRULE",
        "EXRULE",
        "DURATION",
    }
    return (
        not blocked.intersection(fields)
        and "VALARM" not in fields["nested"]
        and len(fields["DTSTART"]) == len(fields["DTEND"]) == 1
    )


def review(snapshot, current, only):
    existing = defaultdict(list)
    for _, name, text in rows(current):
        existing[(name, properties(name, text)["UID"][0])].append(text)
    saved = []
    for i, name, text in rows(snapshot):
        if name in current["records"]:
            saved.append((i, name, text, properties(name, text)))
    counts = Counter((name, f["UID"][0]) for _, name, _, f in saved)
    require(only <= {i for i, _, _, _ in saved})
    plan = {}
    summary = Counter()
    for i, name, text, fields in saved:
        if only and i not in only:
            continue
        key = (name, fields["UID"][0])
        if counts[key] > 1 or len(existing[key]) > 1:
            summary["duplicate"] += 1
        elif existing[key]:
            summary["unchanged" if existing[key][0] == text else "changed"] += 1
        elif not restorable(name, fields):
            summary["manual"] += 1
        else:
            plan[i] = (name, text, fields["UID"][0])
    return plan, dict(summary)


async def restore(call, snapshot, digest, account, calendars, only, approval):
    selected = ({"contacts"} if account else set()) | set(calendars)
    require(selected and selected <= snapshot["records"].keys())
    expected = {name: snapshot["binding"][name] for name in selected}
    if calendars:
        expected["owner"] = snapshot["binding"]["owner"]
    current = await capture(call, account, calendars, snapshot["dates"], expected)
    plan, summary = review(snapshot, current, only)
    # Exclude temporary MCP handles and scan order. Every archived byte and
    # the current selected inventory are bound to this approval.
    inventory = sorted(
        (name, hashlib.sha256(text.encode()).hexdigest())
        for _, name, text in rows(current)
    )
    token = hashlib.sha256(
        encode([digest, expected, inventory, sorted(only), list(plan)])
    ).hexdigest()
    print(f"Create {len(plan)} missing records. Skipped {summary}.")
    if approval is None:
        if plan:
            for i, (name, _, _) in plan.items():
                print(f"  {i} {name}")
            print(
                f"Review these archive entries privately. To approve this exact plan use --apply {token}"
            )
        return
    require(approval == token and plan)
    for i, (name, text, uid) in plan.items():
        print(f"Restoring {i} {name}", flush=True)
        if name == "contacts":
            result = await call("save_contact", vcard=text)
        else:
            result = await call(
                "save_event",
                icalendar=text,
                calendar=name,
                calendar_identity=expected[name],
            )
        require(result["path"])
        written = await read_item(call, name, result["path"], expected)
        require(properties(name, written)["UID"] == [uid])
    print(f"Verified {len(plan)} restored UIDs.")


async def connect(args, account, calendars, aes, source):
    required = {"capabilities"}
    grants, services = set(), set()
    writing = args.command == "restore" and args.apply is not None
    if account:
        required.update(
            {"list_contact_records", "read_contact", "check_contact_account"}
        )
        services.add("contacts")
        grants.add("contact_details")
        if writing:
            required.add("save_contact")
            grants.update({"contact_edit", "contact_create"})
    if calendars:
        required.update({"list_calendars", "list_events", "read_event"})
        services.add("calendar")
        grants.add("event_edit")
        if writing:
            required.add("save_event")
            grants.add("event_create")
    params = StdioServerParameters(command="/usr/local/bin/vultimail-mcp")
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()
        require(required <= {tool.name for tool in (await session.list_tools()).tools})

        async def call(name, **kw):
            require(name in required)
            result = await session.call_tool(name, kw)
            require(not result.isError and isinstance(result.structuredContent, dict))
            return result.structuredContent

        caps = await call("capabilities", check_services=True)
        require(caps["backend"] == "protonlite" and caps["read_only"] is False)
        require(
            grants <= set(caps["grants"])
            and all(caps["status"][k] == "connected" for k in services)
        )
        if args.command == "create":
            dates = date_range(args.start, args.end) if calendars else []
            snapshot = await capture(call, account, calendars, dates)
            store(args.archive, aes, snapshot)
            describe(snapshot)
        else:
            await restore(call, *source, account, calendars, set(args.only), args.apply)


def describe(snapshot):
    print(f"Snapshot {snapshot['started']} through {snapshot['finished']}")
    if snapshot["dates"]:
        print("UTC calendar dates (exclusive end)", *snapshot["dates"])
    for name, records in snapshot["records"].items():
        print(name, len(records))


def extract(snapshot, path):
    path.mkdir(mode=0o700)
    for i, name, text in rows(snapshot):
        suffix = "vcf" if name == "contacts" else "ics"
        write_new(path / f"{i}-{name}.{suffix}", text.encode())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("keygen").add_argument("key", type=Path)
    for command in ("create", "inspect", "extract", "restore"):
        mode = commands.add_parser(command)
        mode.add_argument("archive", type=Path)
        mode.add_argument("--key", required=True, type=Path)
        if command == "extract":
            mode.add_argument("--directory", required=True, type=Path)
        if command in ("create", "restore"):
            mode.add_argument("--contacts", action="store_true")
            mode.add_argument(
                "--account", help="Active address required with --contacts"
            )
            mode.add_argument("--calendar", action="append", default=[])
        if command == "create":
            mode.add_argument("--start", type=dt.date.fromisoformat)
            mode.add_argument("--end", type=dt.date.fromisoformat)
        if command == "restore":
            mode.add_argument("--only", type=int, action="append", default=[])
            mode.add_argument("--apply", help="SHA-256 from a reviewed preview")
    args = parser.parse_args()
    if args.command in ("create", "restore"):
        if args.contacts != bool(args.account) or not (args.contacts or args.calendar):
            parser.error("Choose --contacts with --account and/or --calendar ALIAS")
        if not all(map(alias, args.calendar)) or len(set(args.calendar)) != len(
            args.calendar
        ):
            parser.error("Invalid or repeated alias")
        if args.command == "create" and (args.start or args.end) and not args.calendar:
            parser.error("Date limits need a calendar")
    logging.disable(logging.CRITICAL)
    os.umask(0o077)
    try:
        if args.command == "keygen":
            write_new(args.key, AESGCM.generate_key(bit_length=256))
            return
        aes = cipher(args.key)
        if args.command == "create":
            require(not args.archive.exists())
            asyncio.run(connect(args, args.account, args.calendar, aes, None))
            return
        with private_file(args.archive) as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            source = load(stream, aes)
            if args.command == "restore":
                asyncio.run(connect(args, args.account, args.calendar, aes, source))
            elif args.command == "extract":
                extract(source[0], args.directory)
            else:
                describe(source[0])
    except Exception:  # noqa: BLE001 - avoid leaking account or record details
        raise SystemExit(
            "Stopped. Check archive, key, scope, review and private ProtonLite setup. "
            "For a restore, inspect the last write before previewing again."
        ) from None


if __name__ == "__main__":
    main()
