"""Create-only Android Contacts migration through the enrolled VultiMail MCP relay."""

import argparse
import asyncio
import base64
import hashlib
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

from vultimail_dav import ContactWriteFailure, checked, contact_inventory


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


def plan(call, cards):
    existing = set()
    for _, content in contact_inventory(call):
        ids = re.findall(r"(?im)^UID:([^\r\n]+)", re.sub(r"\r?\n[ \t]", "", content))
        if len(ids) != 1:
            raise ValueError("Unidentifiable contact")
        uid = ids[0]
        if uid in cards:
            if uid in existing or signature(content) != signature(cards[uid]):
                raise ValueError("Conflicting imported UID")
            existing.add(uid)
    return [uid for uid in cards if uid not in existing]


def migrate(call, cards, apply=False, limit=None, delay=0.5):
    pending = plan(call, cards)
    print(
        f"Already verified {len(cards) - len(pending)}, remaining {len(pending)}",
        flush=True,
    )
    if not apply:
        return
    batch = pending[:limit]
    for count, uid in enumerate(batch, 1):
        result = call("save_contact", vcard=cards[uid])
        handle = result["path"]
        if not handle:
            raise RuntimeError("No contact handle")
        saved = call("read_contact", path=handle)
        if (
            saved["path"] != handle
            or not saved["etag"]
            or signature(saved["content"]) != signature(cards[uid])
        ):
            raise RuntimeError("Readback differs")
        if count % 25 == 0:
            print(f"Created and verified {count}", flush=True)
        time.sleep(delay)
    remaining = plan(call, cards)
    if remaining != pending[len(batch) :]:
        raise RuntimeError("Inventory verification failed")
    print(
        f"Verified {len(cards) - len(remaining)} of {len(cards)}, remaining {len(remaining)}",
        flush=True,
    )


async def run(args, cards):
    params = StdioServerParameters(command="/usr/local/bin/vultimail-mcp")
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        invoke = await checked(session, contacts_only=True, account=args.account)
        loop = asyncio.get_running_loop()

        def call(name, **kwargs):
            if name not in {"list_contact_records", "read_contact", "save_contact"}:
                raise PermissionError()
            return asyncio.run_coroutine_threadsafe(invoke(name, kwargs), loop).result(
                timeout=60
            )

        await asyncio.to_thread(migrate, call, cards, args.apply, args.limit)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("vcf", type=Path)
    parser.add_argument("--expected", type=int, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--account", required=True)
    parser.add_argument("--limit", type=int)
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
        except ContactWriteFailure as exc:
            raise SystemExit(
                f"Stopped. {exc} Inspect the last change and run preview before resuming."
            ) from None
        except Exception:  # noqa: BLE001 - never echo contact or provider data
            raise SystemExit(
                "Stopped. Check account, grants and private ProtonLite setup. Inspect the last change and run preview before resuming."
            ) from None


if __name__ == "__main__":
    main()
