"""Create-only Android Contacts migration through the enrolled VultiMail MCP relay."""

import argparse
import asyncio
import concurrent.futures
import base64
import hashlib
import json
import logging
import quopri
import re
import sys
import time
import uuid
from collections import Counter
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from radicale.item import Item

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from vultimail_dav import (
    ContactReadThrottle,
    ContactWriteFailure,
    checked,
    contact_inventory,
)

WRITE_RETRIES = 3


def android_fields(raw):
    """Unfold Android 2.1 properties, including its quoted-printable soft breaks."""
    lines = iter(raw.splitlines())
    pending = None
    for line in lines:
        if line.startswith((b" ", b"\t")) and pending:
            pending += line[1:]
            continue
        if pending:
            yield pending
        pending = line
        if b"ENCODING=QUOTED-PRINTABLE" in line.partition(b":")[0].upper():
            while pending.endswith(b"="):
                part = next(lines, None)
                if part is None:
                    raise ValueError("Broken quoted-printable continuation")
                pending = pending[:-1] + part
    if pending:
        yield pending


def upgrade(line):
    head, sep, value = line.partition(b":")
    name, *params = head.decode("ascii").upper().split(";")
    if not sep or not re.fullmatch("[A-Z][A-Z0-9-]*", name):
        raise ValueError("Malformed property")
    if name in {"BEGIN", "END", "VERSION", "UID"}:
        raise ValueError("Unexpected nested card or identifier")
    options = []
    for param in params:
        if param == "ENCODING=QUOTED-PRINTABLE":
            value = quopri.decodestring(value)
        elif param == "CHARSET=UTF-8":
            continue
        elif param == "ENCODING=BASE64" and name == "PHOTO":
            base64.b64decode(value, validate=True)
            options.append("ENCODING=b")
        elif re.fullmatch("[A-Z0-9-]+", param):
            options.append("TYPE=" + param)
        else:
            raise ValueError("Unsupported Android parameter")
    text = value.decode("utf-8")
    if any(c in text for c in "\r\n\x00\x0b\x0c\x85\u2028\u2029"):
        raise ValueError("Unexpected newline or control character")
    return ";".join([name, *options]) + ":" + text


def v4_properties(props):
    """Convert after fingerprinting so existing Android import UIDs stay stable."""
    emails = [
        i
        for i, prop in enumerate(props)
        if prop.split(";", 1)[0].split(":", 1)[0] == "EMAIL"
    ]
    emails.sort(key=lambda i: "TYPE=PREF" not in props[i].partition(":")[0].split(";"))
    preference = {index: rank for rank, index in enumerate(emails, 1)}
    email = 0
    for index, prop in enumerate(props):
        head, _, value = prop.partition(":")
        name, *params = head.split(";")
        if name == "PRODID":
            continue
        if name == "PHOTO" and "ENCODING=b" in params:
            media = next(
                (p[5:].lower() for p in params if p.startswith("TYPE=")), "jpeg"
            )
            if media == "jpg":
                media = "jpeg"
            yield f"PHOTO:data:image/{media};base64,{value}"
            continue
        types = [p[5:] for p in params if p.startswith("TYPE=") and p != "TYPE=PREF"]
        if name == "EMAIL":
            email += 1
            head = f"item{email}.EMAIL;PREF={preference[index]}"
        else:
            head = name
            if "TYPE=PREF" in params:
                head += ";PREF=1"
        if types:
            head += ";TYPE=" + ",".join(types)
        yield head + ":" + value


def prepare(data):
    cards = {}
    repeats = Counter()
    body = None
    for line in android_fields(data):
        if line == b"BEGIN:VCARD" and body is None:
            body = []
        elif body is None:
            raise ValueError("Expected Android vCard")
        elif line == b"END:VCARD":
            if not body or body[0] != b"VERSION:2.1":
                raise ValueError("Expected Android vCard 2.1")
            props = [upgrade(field) for field in body[1:]]
            if sum(p.startswith("FN:") and bool(p[3:].strip()) for p in props) != 1:
                raise ValueError("Missing formatted name")
            fingerprint = hashlib.sha256("\r\n".join(props).encode()).hexdigest()
            repeats[fingerprint] += 1
            uid = str(
                uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"vultimail:android:{fingerprint}:{repeats[fingerprint]}",
                )
            )
            card = "\r\n".join(
                [
                    "BEGIN:VCARD",
                    "VERSION:4.0",
                    "PRODID:-//protonlite//EN",
                    *v4_properties(props),
                    "UID:" + uid,
                    "END:VCARD",
                    "",
                ]
            )
            if Item(collection_path="contacts", text=card).uid != uid:
                raise ValueError("Unreadable card")
            cards[uid] = card
            body = None
        else:
            body.append(line)
    if body is not None or not cards:
        raise ValueError("Incomplete Android export")
    return cards


def signature(card):
    # Proton stores public and private fields separately and folds long lines.
    return Counter(re.sub(r"\r?\n[ \t]", "", card).strip().splitlines())


def plan(call, cards, created=None):
    def read(name, **kwargs):
        # Sleep outside MCP and the serialized owner service. Retain all prior pages.
        attempt = 0
        while True:
            try:
                return call(name, **kwargs)
            except ContactReadThrottle as exc:
                delay = exc.backoff(attempt)
                attempt += 1
                print(
                    f"Contact read throttled. Retrying the same read in {delay}s.",
                    flush=True,
                )
                time.sleep(delay)

    existing = set()
    confirmed = set()
    for handle, content in contact_inventory(read, bulk=True):
        ids = re.findall(r"(?im)^UID:([^\r\n]+)", re.sub(r"\r?\n[ \t]", "", content))
        if len(ids) != 1:
            raise ValueError("Unidentifiable contact")
        uid = ids[0]
        if created and handle in created:
            if uid not in created[handle]:
                raise ValueError("Unexpected UID for a created contact")
            confirmed.add(handle)
        if uid in cards:
            if uid in existing or signature(content) != signature(cards[uid]):
                raise ValueError("Conflicting imported UID")
            existing.add(uid)
    if created and len(confirmed) != len(created):
        raise RuntimeError("Created contacts missing from inventory")
    return [uid for uid in cards if uid not in existing]


def batches(cards, pending, batch_size):
    if not 1 <= batch_size <= 100:
        raise ValueError("Expected a batch size between 1 and 100")
    group = []
    size = 0
    for uid in pending:
        # Bound escaped IPC size as well as card count, especially for photos.
        cost = len(json.dumps(cards[uid])) + 2
        if group and (len(group) >= batch_size or size + cost > 2 * 1024 * 1024):
            yield group
            group = []
            size = 0
        group.append(uid)
        size += cost
    if group:
        yield group


def recovery_policy(error, group):
    """Allow only known transient failures. Acknowledged chunks are never replayed."""
    message = str(error)
    transient = re.match(
        r"Contact write unconfirmed \((ReadTimeout|ConnectTimeout|ConnectionError|"
        r"SocketTimeout|Deadline|MCPTimeout)(?:,|\))",
        message,
    )
    throttle = re.search(
        r"APIError, HTTP 429(?:, Proton code [0-9]+)?, retry after ([0-9]+)s", message
    )
    if not transient and not throttle:
        return None
    delay = int(throttle[1]) if throttle else 0
    if delay > 300:
        return None
    counts = re.search(r"(\d+)/(\d+) requests acknowledged", message)
    if not counts:
        return delay, set(group)
    done, total = map(int, counts.groups())
    positions = re.search(r"unconfirmed ([0-9/]+)", message)
    if not positions or total != (len(group) + 9) // 10:
        return None
    uncertain = set(map(int, positions[1].split("/")))
    if len(uncertain) != total - done or not uncertain <= set(range(1, total + 1)):
        return None
    return delay, {uid for i, uid in enumerate(group) if i // 10 + 1 in uncertain}


def reconcile(call, cards, created, group, later, eligible, delay):
    # A late commit can appear after a timeout. Require two matching inventories
    # before sending any absent UID, and never re-send a previously observed UID.
    previous = None
    for scan in range(4):
        time.sleep(delay if scan == 0 else 5 * 2 ** (scan - 1))
        remaining = set(plan(call, cards, created))
        missing = remaining.intersection(group)
        if remaining - missing != later or (
            previous is not None and not missing <= previous
        ):
            raise RuntimeError("Inventory changed during recovery")
        if not missing:
            return []
        if missing == previous and missing <= eligible:
            return [uid for uid in group if uid in missing]
        previous = missing
    raise RuntimeError("Could not confirm missing contacts")


def submit(call, cards, group, created):
    vcards = [cards[uid] for uid in group]
    if len(group) == 1 and len(vcards[0].encode()) > 2 * 1024 * 1024:
        paths = [call("save_contact", vcard=vcards[0])["path"]]
    else:
        paths = call("create_contacts", vcards=vcards)["paths"]
    if (
        not isinstance(paths, list)
        or len(paths) != len(group)
        or any(not isinstance(path, str) or not path for path in paths)
        or len(set(paths)) != len(paths)
        or created.keys() & set(paths)
    ):
        raise RuntimeError("Unconfirmed contact batch")
    created.update(dict.fromkeys(paths, frozenset(group)))


def migrate(call, cards, apply=False, limit=None, batch_size=100):
    pending = plan(call, cards)
    print(
        f"Already verified {len(cards) - len(pending)}, remaining {len(pending)}",
        flush=True,
    )
    if not apply:
        return
    batch = pending[:limit]
    if not batch:
        return
    created = {}
    later = set(pending)
    for number, original in enumerate(batches(cards, batch, batch_size), 1):
        later.difference_update(original)
        group = original
        for attempt in range(WRITE_RETRIES + 1):
            try:
                submit(call, cards, group, created)
                break
            except ContactWriteFailure as exc:
                policy = recovery_policy(exc, group)
                if policy is None:
                    raise ContactWriteFailure(
                        f"Group {number} ({len(group)} contacts). {exc}"
                    ) from None
                delay, eligible = policy
                delay = max(delay, 5 * 2**attempt)
                print(
                    f"Group {number} unconfirmed. Checking inventory in {delay}s.",
                    flush=True,
                )
                group = reconcile(call, cards, created, group, later, eligible, delay)
                if not group:
                    break
                if attempt == WRITE_RETRIES:
                    raise ContactWriteFailure(
                        f"Group {number} retry budget exhausted. {exc}"
                    ) from None
                print(
                    f"Group {number} retrying {len(group)} verified missing contacts.",
                    flush=True,
                )
        print(
            f"Processed {len(pending) - len(later)} of {len(batch)}, final readback pending",
            flush=True,
        )
    remaining = plan(call, cards, created)
    if remaining != pending[len(batch) :]:
        raise RuntimeError("Inventory verification failed")
    print(
        f"Verified {len(cards) - len(remaining)} of {len(cards)}, remaining {len(remaining)}",
        flush=True,
    )


async def run(args, cards):
    failure = None
    params = StdioServerParameters(command="/usr/local/bin/vultimail-mcp")
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        invoke = await checked(session, contacts_only=True, account=args.account)
        loop = asyncio.get_running_loop()

        def call(name, **kwargs):
            if name not in {
                "list_contact_records",
                "read_contact",
                "save_contact",
                "create_contacts",
            }:
                raise PermissionError()
            timeout = (
                235
                if name == "create_contacts"
                else 140
                if kwargs.get("export")
                else 60
            )
            future = asyncio.run_coroutine_threadsafe(invoke(name, kwargs), loop)
            try:
                return future.result(timeout=timeout)
            except concurrent.futures.TimeoutError:
                future.cancel()
                if name in ("save_contact", "create_contacts"):
                    raise ContactWriteFailure(
                        "Contact write unconfirmed (MCPTimeout)."
                    ) from None
                raise

        # Keep sanitized errors out of the MCP task group's ExceptionGroup.
        try:
            await asyncio.to_thread(
                migrate, call, cards, args.apply, args.limit, args.batch_size
            )
        except (ContactReadThrottle, ContactWriteFailure) as exc:
            failure = exc
    if failure is not None:
        raise failure


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("vcf", type=Path)
    parser.add_argument("--expected", type=int, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--account", required=True)
    parser.add_argument("--limit", type=int)
    parser.add_argument(
        "--batch-size",
        type=int,
        choices=range(1, 101),
        default=100,
        metavar="1-100",
        help="Contacts per MCP call (default 100)",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--offline", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    if args.limit is not None and (not args.apply or args.limit < 1):
        parser.error("--limit requires --apply and a positive number")
    try:
        data = args.vcf.read_bytes()
        if hashlib.sha256(data).hexdigest() != args.sha256.lower():
            parser.error("Wrong file digest")
        cards = prepare(data)
        if len(cards) != args.expected:
            parser.error("Unexpected card count")
        no_email = sum(
            not re.search(r"(?im)^(?:item[0-9]+\.)?EMAIL[;:]", card)
            for card in cards.values()
        )
        print(f"Validated {len(cards)} contacts, {no_email} without email.", flush=True)
    except Exception:  # noqa: BLE001 - parsing errors may include personal data
        raise SystemExit(
            "File invalid or unreadable. No connector calls made."
        ) from None
    if not args.offline:
        try:
            asyncio.run(run(args, cards))
        except (ContactReadThrottle, ContactWriteFailure) as exc:
            raise SystemExit(
                f"Stopped. {exc} Inspect the last change and run preview before resuming."
            ) from None
        except Exception:  # noqa: BLE001 - never echo contact or provider data
            raise SystemExit(
                "Stopped. Check account, grants and private ProtonLite setup. Inspect the last change and run preview before resuming."
            ) from None


if __name__ == "__main__":
    main()
