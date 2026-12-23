"""Single-account DAV gateway. No Proton credentials or persistent object cache."""

import argparse
import asyncio
import base64
import contextlib
import datetime as dt
import fcntl
import hashlib
import hmac
import http
import json
import logging
import os
import re
import secrets
import socket
import sqlite3
import sys
import tempfile
import threading
import time
from contextvars import ContextVar
from email.utils import formatdate
from functools import partial
from pathlib import Path
from urllib.parse import quote, urlsplit
from xml.etree import ElementTree as ET

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from radicale import config, pathutils, storage, xmlutils
from radicale.app import Application
from radicale.item import Item
from waitress import serve

sys.path.insert(0, str(Path(__file__).resolve().parent))

UTC = dt.timezone.utc  # noqa: UP017 - Ubuntu 22.04 uses Python 3.10
PRINCIPAL = "vulti"
PHONE_TRANSFORMED = ContextVar("phone_transformed", default=False)


def phone_regions(state):
    if state is None:
        return ()
    try:
        values = json.loads((state / "phone-regions.json").read_text())
    except FileNotFoundError:
        return ()
    if not isinstance(values, list) or not all(re.fullmatch("[A-Z]{2}", v) for v in values):
        raise ValueError("Invalid phone regions")
    return values


def configure_regions(state, codes):
    if codes == ["off"]:
        (state / "phone-regions.json").unlink(missing_ok=True)
        return
    from phone_regions import region
    regions = sorted({region(value) for value in codes})
    if not 1 <= len(regions) <= 10:
        raise ValueError("Expected 1 to 10 regions")
    with tempfile.NamedTemporaryFile(mode="w", dir=state, delete=False) as out:
        json.dump(regions,out)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, state / "phone-regions.json")



# None is the unmanaged service. Managed credentials carry a fixed set of
# collection paths, so adding a calendar never expands an old device grant.
DEVICE_COLLECTIONS = ContextVar("device_collections", default=None)


def visible(path):
    allowed = DEVICE_COLLECTIONS.get()
    return allowed is None or "/" not in path or path.split("/")[1] in allowed


TOOLS = {
    "list_contact_records",
    "read_contact",
    "save_contact",
    "list_events",
    "read_event",
    "save_event",
    "update_event",
}
DELETES = {"delete_contact", "delete_event"}
GRANTS = {
    "contact_details",
    "contact_edit",
    "contact_create",
    "event_edit",
    "event_create",
}


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def stamp(value):
    return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def window():
    today = dt.datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return today - dt.timedelta(days=90), today + dt.timedelta(days=365)


def bounds(event):
    start, end = event.dtstart.value, event.dtend.value
    if type(start) is dt.date and type(end) is dt.date:
        return tuple(dt.datetime.combine(v, dt.time(), UTC) for v in (start, end))
    if not all(isinstance(v, dt.datetime) and v.tzinfo for v in (start, end)):
        raise ValueError("Floating times are unsupported")
    return start.astimezone(UTC), end.astimezone(UTC)


def event_changes(item, previous):
    def single(obj):
        card = obj.vobject_item
        if card.contents.get("method") or len(card.contents.get("vevent", [])) != 1:
            raise ValueError("Expected one event")
        event = card.vevent
        if set(event.contents) & {
            "attendee",
            "rdate",
            "exdate",
            "recurrence-id",
        }:
            raise ValueError("Use Proton for scheduling or exceptions")
        if len(event.contents.get("rrule", [])) > (0 if previous else 1):
            raise ValueError("Use Proton to edit recurring events")
        if any(
            len(event.contents.get(k, [])) != 1 for k in ("dtstart", "dtend", "uid")
        ):
            raise ValueError("Incomplete event")
        return event

    event = single(item)
    start, end = bounds(event)
    lo, hi = window()
    if end <= start or start >= hi or end <= lo:
        raise ValueError("Event outside sync window")
    if not previous:
        if "valarm" in event.contents:
            raise ValueError("Create alarms in Proton")
        return {}
    old = single(previous)
    fields = {"summary": "title", "location": "location", "description": "description"}
    ignored = {
        "dtstamp",
        "last-modified",
        "sequence",
        "created",
        "dtstart",
        "dtend",
        *fields,
    }

    def other(e):
        return sorted(
            c.serialize() for c in e.getChildren() if c.name.lower() not in ignored
        )

    if other(event) != other(old):
        raise ValueError("Unsupported event change")
    changes = {}
    for field, name in fields.items():
        if len(event.contents.get(field, [])) > 1:
            raise ValueError("Duplicate field")
        value = getattr(getattr(event, field, None), "value", "")
        if value != getattr(getattr(old, field, None), "value", ""):
            changes[name] = value
    if type(old.dtstart.value) is not type(event.dtstart.value):
        raise ValueError("Cannot convert all-day events")
    if bounds(old) != (start, end):
        if any(type(e.dtstart.value) is dt.date for e in (old, event)):
            raise ValueError("Cannot move all-day events")
        changes.update(start=stamp(start), end=stamp(end))
    return changes


def contact_inventory(call, *, bulk=False, previous=None, cache=None):
    """Index by contact ID, then use batch exports only as a read optimization."""
    records = {}
    revisions = {}
    reused = {}
    previous = previous or {}
    now = time.monotonic()
    total = None
    page = 0
    while True:
        response = call("list_contact_records", page=page)
        if total is None:
            total = response["total"]
        if response["total"] != total:
            raise RuntimeError("Contact inventory changed")
        for row in response["items"]:
            handle = row["contact_id"]
            if not handle or handle in records:
                raise RuntimeError("Duplicate contact handle")
            records[handle] = None
            revision = row.get("revision")
            if isinstance(revision, str) and re.fullmatch("[0-9a-f]{64}", revision):
                revisions[handle] = revision
                old = previous.get(handle)
                if old and old[0] == revision and now - old[1] < 3600:
                    records[handle] = old[2]
                    reused[handle] = old[1]
        if not response["more"]:
            break
        if not response["items"]:
            raise RuntimeError("Missing contact page")
        page += 1
    if len(records) != total:
        raise RuntimeError("Incomplete contact inventory")
    # Export order is independent of the contact index. Some servers return
    # one row per email on export. Never use that response to infer deletion.
    # Compare fresh exports only to each other, never to a cached body.
    missing = sum(content is None for content in records.values())
    if bulk or (total >= 50 and missing >= (total + 49) // 50):
        reused.clear()
        records = dict.fromkeys(records)
        for page in range((total + 49) // 50):
            rows = call("list_contact_records", page=page, export=True)["items"]
            for row in rows:
                handle = row["contact_id"]
                if handle not in records:
                    raise RuntimeError("Contact inventory changed")
                if records[handle] not in (None, row["content"]):
                    raise RuntimeError("Inconsistent contact export")
                records[handle] = row["content"]
            if len(rows) < 50:
                break
    for handle, content in records.items():
        if content is None:
            record = call("read_contact", path=handle)
            if record["path"] != handle or not record["etag"]:
                raise RuntimeError("Invalid contact snapshot")
            content = record["content"]
        if cache is not None and handle in revisions:
            cache[handle] = (revisions[handle], reused.get(handle, now), content)
        yield handle, content


class Snapshot(dict):
    """One complete scan, including the write guards for any UID collisions."""

    def __init__(self, rows=()):
        super().__init__(rows)
        self.source_cache = {}
        self.blocked = {}
        self.blocked_uids = set()

    def add(self, row, previous):
        item = row[0]
        href = item.href
        if href not in self:
            self[href] = row
            return
        # Never merge, edit or remove either source. Keep a previously synced
        # resource visible so phones won't infer a deletion. On cold start
        # serve one deterministic read-only view, independent of export order.
        current = self[href]
        self.blocked[href] = self.blocked.get(href, 1) + 1
        self.blocked_uids.update((item.uid, current[0].uid))
        old = previous.get(href)
        if old and old[0].uid in (item.uid, current[0].uid):
            self[href] = old
        elif item.etag < current[0].etag:
            self[href] = row


class Collection(storage.BaseCollection):
    def __init__(self, bridge, path, kind="", calendar="default"):
        self.bridge = bridge
        self._path = path
        self.kind = kind
        self.calendar = calendar
        self.rows = Snapshot()
        self.last_scan = self.last_report = self.last_write = 0
        self.retry_at = 0
        self.scan_error = ""
        self.failed_writes = {}
        self.overflow = False
        self.history = {}
        self.expires = 0
        self.background = False
        self.ready = False
        self.loading = False
        self.modified = formatdate(usegmt=True)
        self.meta = {}
        if kind:
            self.meta = {
                "tag": "VADDRESSBOOK" if kind == "contact" else "VCALENDAR",
                "D:displayname": "Proton Contacts"
                if kind == "contact"
                else "Proton " + calendar,
            }
            if kind == "event":
                self.meta["C:supported-calendar-component-set"] = "VEVENT"

    @property
    def path(self):
        return self._path

    @property
    def last_modified(self):
        return self.modified

    def get_meta(self, key=None):
        return self.meta if key is None else self.meta.get(key)

    def call(self, name, **args):
        if self.kind == "event":
            pins = getattr(self.bridge.call, "calendar_pins", None)
            if pins:
                args["calendar_identity"] = pins[self.calendar]
        return self.bridge.call(name, **args)

    def handles(self):
        ranges = [{}]
        if self.kind == "event":
            ranges = []
            start, stop = window()
            while start < stop:
                end = min(stop, start + dt.timedelta(days=31))
                ranges.append(
                    {
                        "start": stamp(start),
                        "end": stamp(end),
                        "calendar": self.calendar,
                    }
                )
                start = end
        seen = set()
        for args in ranges:
            offset = 0
            while True:
                page = self.call(
                    "list_" + self.kind + "s", offset=offset, limit=50, **args
                )
                for row in page["items"]:
                    handle = row[self.kind + "_id"]
                    if handle not in seen:
                        seen.add(handle)
                        yield handle
                if not page["more"]:
                    break
                if not page["items"]:
                    raise RuntimeError("Incomplete page")
                offset += len(page["items"])

    def read(self, handle, href=None, expected=None, names=None):
        result = self.call("read_" + self.kind, path=handle)
        if not result["etag"] or result["path"] != handle:
            raise RuntimeError("Invalid snapshot")
        return self.record(handle, result["content"], result["etag"], href, expected, names)

    def record(self, handle, content, tag=None, href=None, expected=None, names=None):
        item = Item(
            collection=self,
            text=content,
            last_modified=formatdate(usegmt=True),
        )
        if not item.uid or (expected and item.uid != expected):
            raise RuntimeError("Invalid UID")
        if href is None:
            if names is None:
                href = self.bridge.href(self.path, item.uid, self.kind)
            else:
                key = digest(item.uid)
                href = names.get(key, key + (".ics" if self.kind == "event" else ".vcf"))
        item.href = href
        return item, handle, tag

    def load_rows(self, names=None):
        rows = Snapshot()
        if self.kind == "contact":
            def read(name, **args):
                attempt = 0
                while True:
                    try:
                        return self.call(name, **args)
                    except ContactReadThrottle as exc:
                        time.sleep(exc.backoff(attempt))
                        attempt += 1

            records = (
                self.record(h, c, href=None, names=names)
                for h, c in contact_inventory(read, previous=self.rows.source_cache, cache=rows.source_cache)
            )
        else:
            records = (self.read(handle, names=names) for handle in self.handles())
        for row in records:
            rows.add(row, self.rows)
        return rows

    def publish(self, rows):
        self.rows = rows if isinstance(rows, Snapshot) else Snapshot(rows)
        self.modified = formatdate(usegmt=True)
        self.expires = time.monotonic() + 600
        self.ready = True
        self.loading = False
        self.last_scan = int(time.time())
        self.scan_error = ""
        self.retry_at = 0
        self.bridge.save_health()

    def activity(self, method, href, status):
        """Record only the outcome. A successful REPORT is not a phone receipt."""
        now = int(time.time())
        if method == "REPORT":
            if status // 100 != 2 or self.last_report == now:
                return
            self.last_report = now
        elif method in ("PUT", "DELETE") and href:
            key = digest(href)
            if status // 100 == 2:
                self.last_write = now
                self.failed_writes.pop(key, None)
            elif status >= 400:
                # Bound memory even for an authenticated client retrying
                # arbitrary filenames. A later success clears that resource.
                self.failed_writes.pop(key, None)
                if len(self.failed_writes) >= 256:
                    self.failed_writes.pop(next(iter(self.failed_writes)))
                    self.overflow = True
                self.failed_writes[key] = (status, now)
            else:
                return
        else:
            return
        self.bridge.save_health()

    def health(self):
        phase = "ready" if self.ready else "loading"
        if self.scan_error:
            phase = "retrying"
        elif self.loading and self.ready:
            phase = "refreshing"
        elif self.rows.blocked:
            phase = "quarantine"
        return {
            "phase": phase,
            "records": len(self.rows),
            "scan": self.last_scan,
            "report": self.last_report,
            "write": self.last_write,
            "error": self.scan_error,
            "retry": self.retry_at,
            "blocked": sum(self.rows.blocked.values()),
            "groups": len(self.rows.blocked),
            "conflicts": [digest(href)[:12] for href in list(self.rows.blocked)[:5]],
            "failed": len(self.failed_writes),
            "overflow": self.overflow,
            "recent": [
                [key[:12], status, when]
                for key, (status, when) in list(self.failed_writes.items())[-5:]
            ],
        }

    def refresh(self):
        if not self.background and self.kind and time.monotonic() >= self.expires:
            self.publish(self.load_rows())

    def start_refresh(self):
        """Called under the storage lock. The loader never holds it during MCP I/O."""
        if self.loading or time.monotonic() < self.expires:
            return
        # Snapshot phone-chosen resource names on the SQLite connection's thread.
        names = dict(self.bridge.db.execute(
            "SELECT uid, href FROM names WHERE collection=?", (self.path,)
        ))
        self.loading = True
        self.bridge.save_health()

        def load():
            delay = 30
            while True:
                try:
                    rows = self.load_rows(names)
                    break
                except Exception as exc:
                    # No writes to an expired collection until a complete scan.
                    # One loader per collection, no storage/relay lock during backoff.
                    error = dav_error(exc)
                    wait = max(delay, error.retry)
                    with self.bridge.lock:
                        self.scan_error = error.category
                        self.retry_at = int(time.time()) + wait
                        self.bridge.save_health()
                    report_failure(self.kind, "refresh", error, wait)
                    time.sleep(wait)
                    delay = min(600, delay * 2)
            with self.bridge.lock:
                self.publish(rows)

        threading.Thread(target=load, name="dav-" + self.kind, daemon=True).start()

    def get_all(self):
        self.refresh()
        return [r[0] for r in self.rows.values()]

    def get_multi(self, hrefs):
        self.refresh()
        return [(h, self.rows[h][0] if h in self.rows else None) for h in hrefs]

    def sync(self, old_token=""):
        if self.background and not self.ready:
            # Only metadata PROPFIND reaches this branch. Do not issue a token.
            return "", []
        current = {i.href: i.etag for i in self.get_all()}
        token = "https://vultimail.invalid/sync/" + self.etag.strip('"')
        if old_token and old_token != token and old_token not in self.history:
            raise ValueError("Expired sync token")
        old = current if old_token == token else self.history.get(old_token, {})
        self.history[token] = current
        if len(self.history) > 32:
            del self.history[next(iter(self.history))]
        return token, sorted(
            k for k in old.keys() | current.keys() if old.get(k) != current.get(k)
        )

    def reviewed(self, href):
        if href in self.rows.blocked:
            raise DAVFailure(409, "duplicate")
        item, handle, tag = self.rows[href]
        if tag is None:
            # Export records may not have the same snapshot as a single GET.
            current, _, tag = self.read(handle, href, item.uid)
            if current.etag != item.etag:
                self.rows.source_cache.pop(handle, None)
                self.expires = 0
                raise DAVFailure(412, "conflict")
        return item, handle, tag

    def delete(self, href=None):
        if not href or href not in self.rows:
            raise PermissionError()
        _, handle, tag = self.reviewed(href)
        self.expires = 0
        self.rows.source_cache.pop(handle, None)
        result = self.call(
            "delete_" + self.kind, **{self.kind + "_id": handle, "snapshot": tag}
        )
        if result.get("deleted") is not True:
            raise RuntimeError("Unconfirmed deletion")
        del self.rows[href]
        self.modified = formatdate(usegmt=True)

    def upload(self, href, item):
        self.refresh()
        if item.uid in self.rows.blocked_uids:
            raise DAVFailure(409, "duplicate")
        old, handle, tag = self.reviewed(href) if href in self.rows else (None, "", "")
        if not item.uid or not re.fullmatch(r"[a-zA-Z0-9_.@+-]{1,240}", href):
            raise ValueError("Invalid resource")
        if old and item.uid != old.uid:
            raise ValueError("UID changed")
        if self.kind == "contact":
            card = item.vobject_item
            if len(card.contents.get("uid", [])) != 1 or not card.contents.get("fn"):
                raise ValueError("Missing contact name or unique ID")

            text = item.serialize()
            regions = phone_regions(self.bridge.phone_state)
            if regions:
                from phone_regions import normalize_changes

                updated = normalize_changes(text, old.serialize() if old else None, regions)
                if updated != text:
                    PHONE_TRANSFORMED.set(True)
                    text = updated
            method, args = (
                "save_contact",
                {"vcard": text, "path": handle, "etag": tag},
            )
        elif self.kind == "event":
            changes = event_changes(item, old)
            if old:
                if not changes:
                    return old, old
                method, args = (
                    "update_event",
                    dict(event_id=handle, snapshot=tag, **changes),
                )
            else:
                method, args = (
                    "save_event",
                    {"icalendar": item.serialize(), "calendar": self.calendar},
                )
        else:
            raise ValueError("No collection")
        if not old:
            self.bridge.reserve(self.path, item.uid, href)
        self.rows.source_cache.pop(handle, None)
        expires, self.expires = self.expires, 0
        try:
            result = self.call(method, **args)
        except Exception as exc:
            error = dav_error(exc)
            if error.status in (400, 422):
                self.expires = expires
            # An uncertain write is never replayed. Require a fresh scan before
            # another write so a committed create can be discovered by its UID.
            raise error from None
        try:
            row = self.read(result.get("path", handle), href, item.uid)
        except Exception:
            raise DAVFailure(503, "readback", 30) from None
        self.rows[href] = row
        self.expires = expires
        self.modified = formatdate(usegmt=True)
        return row[0], old


class Bridge(storage.BaseStorage):
    def __init__(self, configuration, call, db, calendars):
        super().__init__(configuration)
        self.call = call
        self.phone_state = None
        self.lock = threading.RLock()
        self.health_path = None
        self.db = db
        db.execute(
            "CREATE TABLE IF NOT EXISTS names (collection TEXT, uid TEXT, href TEXT, "
            "PRIMARY KEY(collection,uid), UNIQUE(collection,href))"
        )
        self.collections = {p: Collection(self, p) for p in ("", PRINCIPAL)}
        path = PRINCIPAL + "/contacts"
        self.collections[path] = Collection(self, path, "contact")
        for alias in calendars:
            if not re.fullmatch(r"default|calendar-[1-9][0-9]*", alias):
                raise ValueError("Invalid calendar alias")
            path = PRINCIPAL + "/" + alias
            col = Collection(self, path, "event", alias)
            if isinstance(calendars, dict):
                color, name = calendars[alias]
                col.meta.update(
                    {"D:displayname": name, "ICAL:calendar-color": "#" + color + "FF"}
                )
            self.collections[path] = col

    def save_health(self):
        """Atomic private snapshot, written under the storage lock by the bot."""
        if not self.health_path:
            return
        data = {
            "instance": self.instance,
            "collections": {
                col.path.split("/")[1]: col.health()
                for col in self.collections.values() if col.kind
            },
        }
        temp = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", dir=self.health_path.parent, delete=False
            ) as out:
                temp = out.name
                json.dump(data, out)
            os.replace(out.name, self.health_path)
        except OSError:
            # An unwritable status directory must never abort a phone write.
            if temp:
                with contextlib.suppress(OSError):
                    os.unlink(temp)
            print("DAV health snapshot unavailable", file=sys.stderr, flush=True)

    def href(self, path, uid, kind):
        key = digest(uid)
        row = self.db.execute(
            "SELECT href FROM names WHERE collection=? AND uid=?", (path, key)
        ).fetchone()
        return row[0] if row else key + (".vcf" if kind == "contact" else ".ics")

    def reserve(self, path, uid, href):
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO names VALUES (?,?,?)", (path, digest(uid), href)
            )

    def acquire_lock(self, *args, **kwargs):
        return self.lock

    def discover(self, path, depth="0", *args, **kwargs):
        path = path.strip("/")
        # Enforce the scope inside discovery as well as on direct requests.
        # REPORT can resolve resource URLs independently of the request path.
        if not visible(path):
            return
        if path in self.collections:
            col = self.collections[path]
            yield col
            if depth != "0":
                for key, child in self.collections.items():
                    if not visible(child.path):
                        continue
                    if key and key.rpartition("/")[0] == path:
                        yield child
                yield from col.get_all()
        else:
            parent, _, href = path.rpartition("/")
            if parent in self.collections:
                for _, item in self.collections[parent].get_multi([href]):
                    if item:
                        yield item


def origin(url):
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.path not in ("", "/")
        or not re.fullmatch(r"[A-Za-z0-9.-]+(:[0-9]{1,5})?", parsed.netloc)
        or not (parsed.port is None or parsed.port > 0)
        or parsed.query
        or parsed.fragment
        or not url.isascii()
        or any(c.isspace() for c in url)
    ):
        raise ValueError("Use an HTTPS origin without credentials or a path")
    return "https://" + parsed.netloc


def setup_uri(url, username, ticket=None):
    base = origin(url)
    if ticket:
        return "davx5://setup?config=" + base + "/pair/" + ticket + ".json"
    return "davx5://" + quote(username, safe="") + "@" + urlsplit(base).netloc + "/"


def show_setup(uri, url, username, private, calendar=False, profiles=None):
    import segno

    print(f"DAVx⁵ · {url}/ · {username}")
    if private:
        print("Private QR. Scan once within 5 minutes. Do not share or save it.")
    segno.make_qr(uri).terminal(compact=True)
    if private:
        print("1. Open DAVx⁵ → + → QR code / connection profile.")
        print(
            "2. Scan above and log in. This pairs the Pixel without your Proton password."
        )
    else:
        print(
            "1. Scan with a camera that opens davx5:// links, or select URL and username in DAVx⁵."
        )
        print("2. Enter the Pixel device password from private pairing.")
    if calendar:
        names = (
            ", ".join(name for _, name in profiles.values())
            if profiles
            else "Proton default"
        )
        print(
            f"3. Select {names}. Select Proton Contacts only once across accounts. Allow Calendar and Contacts access and tap Sync."
        )
    else:
        print("3. Select Proton Contacts only. Allow Contacts access and tap Sync.")


class Devices:
    """Read device credentials at request time. File locks serialize ticket redemption."""

    def __init__(self, state, *, managed=False):
        self.state = state
        self.managed = managed
        self.pins = None

    def bind(self, pins):
        """Baseline old pairings once. New grants record their own calendar identities."""
        path = self.state / "calendar-pins.json"
        legacy = json.loads(path.read_text())["legacy"] if path.exists() else {}
        for alias, identity in pins.items():
            if legacy.setdefault(alias, identity) != identity:
                if not self.managed:
                    raise PermissionError("Unmanaged calendar binding changed")
                print("Calendar binding changed. Review device grants.", file=sys.stderr)
        self.pins = {"legacy": legacy, "active": pins}
        with tempfile.NamedTemporaryFile(mode="w", dir=self.state, delete=False) as out:
            json.dump(self.pins, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(out.name, path)

    def pin_grant(self, record, aliases):
        record.pop("pins", None)
        path = self.state / "calendar-pins.json"
        if aliases and path.exists():
            active = json.loads(path.read_text())["active"]
            if not set(aliases) <= active.keys():
                raise ValueError("Verify configured calendars before granting access")
            record["pins"] = {alias: active[alias] for alias in aliases}

    def enroll(self, label, username, url=None, *, calendar=False, aliases=()):
        secret = secrets.token_urlsafe(32)
        record = {"user": username}
        if calendar:
            self.pin_grant(record, aliases or ["default"])
            record["calendar"] = True
            if aliases:
                record["aliases"] = list(aliases)
        if url:
            record.update(
                ticket=digest(secret), expires=time.time() + 300, base=origin(url)
            )
        else:
            record.update(key=digest(secret))
        with (self.state / (label + ".device")).open("x") as f:
            json.dump(record, f)
        return secret

    def set_calendars(self, label, username, aliases):
        """Update only a completed managed pairing. No password or ticket is issued."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", label):
            raise ValueError("Invalid label")
        path = self.state / (label + ".device")
        with path.open("r") as current:
            fcntl.flock(current, fcntl.LOCK_EX)
            raw = current.read().strip()
            record = (
                {"user": PRINCIPAL, "key": raw}
                if re.fullmatch("[0-9a-f]{64}", raw)
                else json.loads(raw)
            )
            if (
                record.get("user") != username
                or "ticket" in record
                or "expires" in record
                or not re.fullmatch("[0-9a-f]{64}", record.get("key", ""))
            ):
                raise ValueError("No confirmed pairing for this username")
            self.pin_grant(record, aliases)
            record.pop("aliases", None)
            record.pop("calendar", None)
            if aliases:
                record.update(calendar=True, aliases=list(aliases))
            tmp = self.state / (".device-" + secrets.token_hex(16))
            try:
                with tmp.open("x") as pending:
                    json.dump(record, pending)
                    pending.flush()
                    os.fsync(pending.fileno())
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)

    def match(self, secret, user=None):
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", secret):
            return None
        for path in self.state.glob("*.device"):
            with path.open("r+") as f:
                fcntl.flock(f, fcntl.LOCK_EX)
                raw = f.read().strip()
                if not raw:
                    continue
                record = (
                    {"user": PRINCIPAL, "key": raw}
                    if re.fullmatch("[0-9a-f]{64}", raw)
                    else json.loads(raw)
                )
                key = "key" if user is not None else "ticket"
                if not hmac.compare_digest(record.get(key, ""), digest(secret)):
                    continue
                if record.get("expires", float("inf")) <= time.time():
                    return None
                if user is not None:
                    if user != record["user"]:
                        return None
                    result = True
                    if self.managed:
                        aliases = (
                            record.get("aliases", ["default"])
                            if record.get("calendar") is True
                            else []
                        )
                        if self.pins is not None:
                            granted = record.get("pins", self.pins["legacy"])
                            aliases = [
                                alias for alias in aliases
                                if alias in self.pins["active"]
                                and granted.get(alias) == self.pins["active"][alias]
                            ]
                        result = frozenset(["contacts", *aliases])
                    if "expires" not in record:
                        return result
                    del record["expires"]
                else:
                    password = secrets.token_urlsafe(32)
                    result = {
                        "baseRoot": record.pop("base"),
                        "basicAuth": {"username": record["user"], "password": password},
                    }
                    del record["ticket"]
                    record.update(key=digest(password), expires=time.time() + 300)
                f.seek(0)
                json.dump(record, f)
                f.truncate()
                return result
        return None


class DAVFailure(Exception):
    def __init__(self, status, category, retry=0):
        super().__init__(category)
        self.status = status
        self.category = category
        self.retry = retry


def dav_error(exc):
    if isinstance(exc, DAVFailure):
        return exc
    if isinstance(exc, ContactReadThrottle):
        return DAVFailure(429, "rate-limit", max(1, exc.delay))
    if isinstance(exc, ContactWriteFailure):
        detail = str(exc)
        if "HTTP 429" in detail:
            match = re.search(r"retry after ([0-9]{1,3})s", detail)
            return DAVFailure(429, "rate-limit", max(1, int(match[1])) if match else 60)
        if "HTTP 412" in detail or "(ContactConflict" in detail:
            return DAVFailure(412, "conflict")
        if "HTTP 409" in detail:
            return DAVFailure(409, "conflict")
        if any(key in detail for key in ("HTTP 400", "HTTP 422", "(ValueError", "(ContactValidation")):
            return DAVFailure(422, "validation")
        if "HTTP 403" in detail or "HTTP 401" in detail:
            return DAVFailure(403, "permission")
        if "Timeout" in detail or "Deadline" in detail:
            return DAVFailure(503, "timeout", 30)
    if isinstance(exc, TimeoutError):
        return DAVFailure(503, "timeout", 30)
    return DAVFailure(503, "unconfirmed", 30)


def report_failure(kind, action, error, retry):
    # No URLs, records, exceptions, headers or server-supplied text in logs.
    message = (
        f"DAV {kind} {action} {error.category} status={error.status} retry={retry}"
    )
    print(message, file=sys.stderr, flush=True)
    if sys.platform.startswith("linux"):
        import syslog

        syslog.syslog(syslog.LOG_WARNING, message)


class GatewayApplication(Application):
    def _handle_request(self, environ):
        token = PHONE_TRANSFORMED.set(False)
        try:
            try:
                status, headers, result = super()._handle_request(environ)
                if PHONE_TRANSFORMED.get():
                    # A transformed PUT must not assert the submitted representation
                    # has the saved ETag. Clients can fetch the canonical contact.
                    headers = [(k, v) for k, v in headers if k.lower() != "etag"]
                return status, headers, result
            finally:
                PHONE_TRANSFORMED.reset(token)
        except (
            DAVFailure,
            ContactWriteFailure,
            ContactReadThrottle,
            TimeoutError,
            ConnectorFailure,
        ) as exc:
            error = dav_error(exc)
            kind = "contact" if "/contacts/" in environ["PATH_INFO"] else "event"
            report_failure(kind, "request", error, error.retry)
            headers = [("Content-Length", "0"), ("Cache-Control", "no-store")]
            if error.retry:
                headers.append(("Retry-After", str(error.retry)))
            return f"{error.status} {http.HTTPStatus(error.status).phrase}", headers, []

    @property
    def contacts(self):
        return self._storage.collections[PRINCIPAL + "/contacts"]

    def _xml_response(self, xml_content):
        # Radicale includes computed properties even in an empty allprop request.
        # Mark those unavailable during discovery instead of advertising an empty
        # address book, a bogus change token or a zero content length.
        loading = {col.path for col in self._storage.collections.values()
                   if col.background and not col.ready}
        if loading:
            dynamic = {
                xmlutils.make_clark(key)
                for key in (
                    "D:getetag",
                    "D:sync-token",
                    "CS:getctag",
                    "D:getcontentlength",
                    "D:getlastmodified",
                    "RADICALE:getcontentcount",
                )
            }
            for response in xml_content.findall("{DAV:}response"):
                href = response.findtext("{DAV:}href", "")
                if not any(href.rstrip("/").endswith("/" + path) for path in loading):
                    continue
                pending = ET.Element("{DAV:}prop")
                for part in response.findall("{DAV:}propstat"):
                    props = part.find("{DAV:}prop")
                    if props is None:
                        continue
                    for prop in list(props):
                        if prop.tag in dynamic:
                            props.remove(prop)
                            ET.SubElement(pending, prop.tag)
                    if not len(props):
                        response.remove(part)
                if len(pending):
                    part = ET.SubElement(response, "{DAV:}propstat")
                    part.append(pending)
                    ET.SubElement(
                        part, "{DAV:}status"
                    ).text = "HTTP/1.1 503 Service Unavailable"
        return super()._xml_response(xml_content)

    def dispatch(self, env, respond):
        path = pathutils.sanitize_path(env["PATH_INFO"]).strip("/")
        if not visible(path):
            respond("403 Forbidden", [])
            return [b""]
        method = env["REQUEST_METHOD"]
        storage = self._storage
        if storage.health_path and method in ("PUT", "DELETE", "REPORT"):
            parent, _, href = path.rpartition("/")
            target = storage.collections.get(path if method == "REPORT" else parent)
            if target and target.kind:
                original = respond

                def track(status, headers, *args):
                    with storage.lock:
                        target.activity(method, href, int(status[:3]))
                    return original(status, headers, *args)

                respond = track
        if not self.contacts.background:
            return self(env, respond)
        with self._storage.lock:
            for col in self._storage.collections.values():
                if not col.background or not visible(col.path):
                    continue
                col.start_refresh()
                if path != col.path and not path.startswith(col.path + "/"):
                    continue
                if method == "OPTIONS" or (method == "PROPFIND" and path == col.path
                                           and env.get("HTTP_DEPTH", "0") == "0"):
                    break
                writing = method in ("DELETE", "PUT")
                if not col.ready or (writing and time.monotonic() >= col.expires):
                    respond("503 Service Unavailable",
                            [("Retry-After", "30"), ("Cache-Control", "no-store")])
                    return [b""]
                if writing:
                    # Do not allow a background scan to overwrite an accepted edit.
                    return self(env, respond)
                break
        return self(env, respond)


def application(call, db, calendars, devices, allow_delete=False, *, background=True):
    cfg = config.load([])
    cfg.update(
        {
            "storage": {
                "type": partial(Bridge, call=call, db=db, calendars=calendars),
                "strict_preconditions": "True",
            },
            "auth": {"type": "remote_user"},
            "rights": {
                "type": "owner_only",
                "permit_delete_collection": "False",
                "permit_overwrite_collection": "False",
            },
            "web": {"type": "none"},
        }
    )
    app = GatewayApplication(cfg)
    instance = secrets.token_hex(16)
    app.contacts.bridge.phone_state = devices.state
    if devices.managed:
        app.contacts.bridge.instance = instance
        app.contacts.bridge.health_path = devices.state / "health.json"
    if background:
        with app.contacts.bridge.lock:
            for col in app.contacts.bridge.collections.values():
                if col.kind:
                    col.background = True
                    col.start_refresh()

    # Proxies can collapse every client onto one address. Do not trust forwarded
    # IP headers. Bound credential checks globally, including ticket guesses.
    failures = []
    lock = threading.Lock()

    def gateway(env, respond):
        now = time.monotonic()
        with lock:
            if failures and now - failures[0] >= 60:
                failures.clear()
            if len(failures) >= 60:
                respond("429 Too Many Requests", [("Retry-After", "60")])
                return [b""]

        def failed():
            with lock:
                failures.append(now)

        ticket = re.fullmatch(r"/pair/([A-Za-z0-9_-]{43})[.]json", env["PATH_INFO"])
        if ticket:
            headers = [
                ("Cache-Control", "no-store"),
                ("Content-Type", "application/json"),
            ]
            profile = (
                devices.match(ticket[1]) if env["REQUEST_METHOD"] == "GET" else None
            )
            if not profile:
                failed()
                respond("404 Not Found", headers)
                return [b""]
            respond("200 OK", headers)
            return [json.dumps(profile).encode()]
        encoded_auth = env.pop("HTTP_AUTHORIZATION", "")
        try:
            scheme, encoded = encoded_auth.split()
            user, secret = (
                base64.b64decode(encoded, validate=True).decode("ascii").split(":", 1)
            )
            valid = scheme.lower() == "basic" and devices.match(secret, user)
        except (ValueError, UnicodeError):
            valid = False
        if not valid:
            if encoded_auth:
                failed()
            respond(
                "401 Unauthorized",
                [
                    ("WWW-Authenticate", 'Basic realm="VultiMail"'),
                    ("X-VultiMail-DAV", instance),
                    ("Cache-Control", "no-store"),
                ],
            )
            return [b""]
        env["REMOTE_USER"] = PRINCIPAL
        method = env["REQUEST_METHOD"]
        if method == "DELETE" and allow_delete:
            if not re.fullmatch(r'"[0-9a-f]{64}"', env.get("HTTP_IF_MATCH", "")):
                respond("412 Precondition Failed", [])
                return [b""]
        elif method not in {"GET", "HEAD", "PROPFIND", "REPORT", "OPTIONS", "PUT"} or (
            method == "PUT" and len(env["PATH_INFO"].strip("/").split("/")) != 3
        ):
            respond("403 Forbidden", [])
            return [b""]
        token = DEVICE_COLLECTIONS.set(None if valid is True else valid)
        try:
            return app.dispatch(env, respond)
        finally:
            DEVICE_COLLECTIONS.reset(token)

    return gateway


class ContactReadThrottle(RuntimeError):
    def backoff(self, attempt):
        if attempt >= 5 or not 0 <= self.delay <= 300:
            raise self
        return max(self.delay, 2 ** (attempt + 1))

    def __init__(self, delay):
        self.delay = delay
        super().__init__("Contact read rate limit reached.")


class ConnectorFailure(RuntimeError):
    """A failed relay operation, scoped to its caller."""


class ContactWriteFailure(RuntimeError):
    """Only a fixed error category and optional numeric codes may be displayed."""


async def checked(
    session, allow_delete=False, contacts_only=False, *, account=None, profiles=None, devices=None
):
    allowed = TOOLS | (DELETES if allow_delete else set())
    required = GRANTS
    services = ("calendar", "contacts")
    if contacts_only:
        allowed = {tool for tool in allowed if "contact" in tool}
        required = {grant for grant in GRANTS if grant.startswith("contact_")}
        services = ("contacts",)
    if profiles:
        allowed = allowed | {"list_calendars"}
    if account is not None:
        allowed = allowed | {"check_contact_account", "create_contacts"}
    await session.initialize()
    names = {tool.name for tool in (await session.list_tools()).tools}
    if not {"capabilities", *allowed} <= names:
        raise RuntimeError("Missing DAV tools")

    async def call(name, args):
        if name not in allowed | {"capabilities"}:
            raise PermissionError()
        response = await session.call_tool(name, args)
        if response.isError and name in (
            "list_contact_records",
            "read_contact",
            "check_contact_account",
        ):
            for block in response.content:
                match = re.search(
                    r"Contact read throttled \(retry after ([0-9]{1,3})s\)\.",
                    getattr(block, "text", ""),
                )
                if match and int(match[1]) <= 300:
                    raise ContactReadThrottle(int(match[1]))
        if response.isError and name in ("save_contact", "create_contacts"):
            for block in response.content:
                match = re.search(
                    r"Contact write unconfirmed \((?:ContactConflict|ContactValidation|ContactCreateError|APIError|ProtonError|"
                    r"ValueError|KeyError|ReadTimeout|ConnectTimeout|ConnectionError|"
                    r"Deadline|SocketTimeout|MissingReply|Unknown)"
                    r"(?:, HTTP [1-5][0-9]{2})?(?:, Proton code [0-9]{1,6})?"
                    r"(?:, retry after [0-9]{1,3}s)?"
                    r"(?:, [0-9]/(?:10|[1-9]) requests acknowledged"
                    r"(?:, unconfirmed (?:10|[1-9])(?:/(?:10|[1-9])){0,9})?)?\)\.",
                    getattr(block, "text", ""),
                )
                if match:
                    raise ContactWriteFailure(match.group())
        if response.isError or not isinstance(response.structuredContent, dict):
            raise RuntimeError("Connector operation failed")
        return response.structuredContent

    caps = await call("capabilities", {"check_services": True})
    if (
        caps["backend"] != "protonlite"
        or caps["read_only"]
        or not required <= set(caps["grants"])
        or any(caps["status"][s] != "connected" for s in services)
    ):
        raise PermissionError("DAV services unavailable")
    if profiles:
        # Check enrollment and the actual calendar ACL before taking traffic.
        inventory = await call("list_calendars", {})
        if inventory.get("connected") is not True or not set(profiles) <= set(
            inventory["calendars"]
        ):
            raise PermissionError("Calendar alias unavailable")
        if devices is not None:
            pins = {alias: inventory["identities"][alias] for alias in profiles}
            if not all(re.fullmatch("[0-9a-f]{64}", value) for value in pins.values()):
                raise PermissionError("Missing calendar identity")
            devices.bind(pins)
            call.calendar_pins = pins
        start = dt.datetime.now(UTC)
        for alias in profiles:
            try:
                page = await call(
                    "list_events",
                    {
                        "calendar": alias,
                        **({"calendar_identity": pins[alias]} if devices is not None else {}),
                        "start": stamp(start),
                        "end": stamp(start + dt.timedelta(days=1)),
                        "limit": 1,
                        "offset": 0,
                    },
                )
                if not isinstance(page.get("items"), list):
                    raise PermissionError("Calendar unavailable")
            except Exception as exc:
                # Alias membership is authoritative. A temporary event read failure
                # is retried by its loader and must not block unrelated discovery.
                error = dav_error(exc)
                report_failure("event", "preflight", error, error.retry)
    if account is not None:
        attempt = 0
        while True:
            try:
                result = await call("check_contact_account", {"address": account})
                break
            except ContactReadThrottle as exc:
                await asyncio.sleep(exc.backoff(attempt))
                attempt += 1
        if result.get("matches") is not True:
            raise PermissionError("Address is not active on the connected Proton account")
    return call


def relay_call(invoke, loop):
    lock = threading.Lock()

    def call(name, **kwargs):
        with lock:
            future = asyncio.run_coroutine_threadsafe(invoke(name, kwargs), loop)
            try:
                return future.result(timeout=140 if kwargs.get("export") else 60)
            except (ContactReadThrottle, ContactWriteFailure):
                raise
            except TimeoutError:
                future.cancel()
                raise
            except Exception:
                raise ConnectorFailure("Connector operation failed") from None

    return call


async def run(state, calendars, allow_delete, listener=None):
    devices = Devices(state, managed=listener is not None)
    params = StdioServerParameters(command="/usr/local/bin/vultimail-mcp")
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        invoke = await checked(
            session,
            allow_delete,
            contacts_only=not calendars,
            profiles=calendars, devices=devices,
        )
        loop = asyncio.get_running_loop()
        call = relay_call(invoke, loop)
        if calendars:
            call.calendar_pins = invoke.calendar_pins

        with contextlib.closing(
            sqlite3.connect(state / "names.sqlite", check_same_thread=False)
        ) as db:
            gateway = application(call, db, calendars, devices, allow_delete)

            await asyncio.to_thread(
                serve,
                gateway,
                **(
                    {"sockets": [listener]}
                    if listener
                    else {"listen": "127.0.0.1:5232"}
                ),
                max_request_header_size=16384,
                connection_limit=64,
                channel_timeout=60,
                max_request_body_size=2**20,
                expose_tracebacks=False,
            )


def health_report(state, instance):
    """Read as the bot. Render only bounded counts, timestamps and fixed labels."""
    fd = os.open(state / "health.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        data = json.loads(stream.read(256 * 1024))
    if not instance or data["instance"] != instance:
        raise ValueError("Stale worker")

    def utc(epoch):
        if not epoch:
            return "-"
        return dt.datetime.fromtimestamp(int(epoch), UTC).strftime("%Y-%m-%d %H:%M:%S")

    lines = ["DAV sync health (UTC, current worker)", "Phone normalization " + (" ".join(phone_regions(state)) or "off")]
    for alias, row in data["collections"].items():
        if not re.fullmatch(r"contacts|default|calendar-[1-9][0-9]*", alias):
            raise ValueError("Unknown collection")
        phase = row["phase"]
        if phase not in ("ready", "retrying", "loading", "refreshing", "quarantine"):
            raise ValueError("Unknown state")
        lines.append(
            f"{alias}   {phase}   {int(row['records'])} visible   "
            f"{int(row['blocked'])} blocked in {int(row['groups'])} conflicts   "
            f"{int(row['failed'])} failed writes"
            + (" (truncated)" if row["overflow"] else "")
        )
        lines.append(
            f"  Last scan {utc(row['scan'])}   REPORT {utc(row['report'])}   "
            f"write {utc(row['write'])}"
        )
        if row["error"]:
            if not re.fullmatch("[a-z-]{1,30}", row["error"]):
                raise ValueError("Invalid category")
            lines.append(f"  Scan error {row['error']}   next retry {utc(row['retry'])}")
        for key in row["conflicts"]:
            if not re.fullmatch("[0-9a-f]{12}", key):
                raise ValueError("Invalid fingerprint")
            lines.append(f"  Resource {key}   UID conflict")
        for key, status, when in row["recent"]:
            if not re.fullmatch("[0-9a-f]{12}", key):
                raise ValueError("Invalid fingerprint")
            lines.append(f"  Resource {key}   HTTP {int(status)}   {utc(when)}")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--grant-calendar", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--listen-fd", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--allow-delete", action="store_true")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--calendar", action="append")
    scope.add_argument("--contacts-only", action="store_true")
    scope.add_argument(
        "--calendar-profile",
        action="append",
        nargs=3,
        metavar=("ALIAS", "RRGGBB", "NAME"),
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--pair")
    mode.add_argument("--revoke")
    mode.add_argument("--set-device-calendars", help=argparse.SUPPRESS)
    mode.add_argument("--set-phone-regions", nargs="+", help=argparse.SUPPRESS)
    mode.add_argument("--report-health", help=argparse.SUPPRESS)
    mode.add_argument(
        "--setup-qr", action="store_true", help="Print a password-free camera QR"
    )
    parser.add_argument("--username", default=PRINCIPAL)
    parser.add_argument(
        "--url", type=origin, help="Private HTTPS origin for DAVx⁵ QR setup"
    )
    args = parser.parse_args()
    profiles = {}
    for alias, color, name in args.calendar_profile or []:
        if (
            not re.fullmatch(r"default|calendar-[1-9][0-9]*", alias)
            or alias in profiles
            or not re.fullmatch("[0-9a-fA-F]{6}", color)
            or not name.isprintable()
            or not name.strip()
        ):
            parser.error("Invalid calendar profile")
        profiles[alias] = (color.upper(), name)
    os.umask(0o077)
    if not re.fullmatch("[a-zA-Z0-9@._+-]{1,128}", args.username):
        parser.error("Invalid DAV username")
    if args.setup_qr:
        if not args.url:
            parser.error("Specify --url for camera setup")
        show_setup(setup_uri(args.url, args.username), args.url, args.username, False)
        return
    if args.url and not args.pair:
        parser.error("--url requires --pair or --setup-qr")
    state = args.state
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    if (
        state.is_symlink()
        or state.stat().st_uid != os.getuid()
        or state.stat().st_mode & 0o077
    ):
        parser.error("Use a private state directory (0700)")
    if args.set_phone_regions is not None:
        try:
            configure_regions(state, args.set_phone_regions)
        except (argparse.ArgumentTypeError, ValueError, ImportError):
            parser.error("Choose supported two-letter regions or off. Check DAV dependencies.")
        print("Phone normalization", " ".join(phone_regions(state)) or "off")
        return
    if args.report_health is not None:
        try:
            print(health_report(state, args.report_health))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
            raise SystemExit("Current DAV health unavailable. Retry after startup.") from None
        return
    if args.set_device_calendars is not None:
        if not (profiles or args.contacts_only or args.calendar):
            parser.error("Choose device scope explicitly")
        try:
            Devices(state, managed=True).set_calendars(
                args.set_device_calendars, args.username, profiles or args.calendar or ()
            )
        except (OSError, ValueError, TypeError, AttributeError):
            parser.error("Check the device label, username and completed pairing.")
        print("Existing device access updated. Refresh DAV collections.")
        return
    label = args.pair if args.pair is not None else args.revoke
    if label is not None:
        if not re.fullmatch("[A-Za-z0-9_-]{1,48}", label):
            parser.error("Invalid device label")
        path = state / (label + ".device")
        if args.revoke is not None:
            path.unlink()
        else:
            try:
                secret = Devices(state).enroll(
                    label,
                    args.username,
                    args.url,
                    calendar=args.grant_calendar,
                    aliases=profiles,
                )
            except FileExistsError:
                parser.error(
                    "Label already paired or pending. Revoke it first to replace it."
                )
            if args.url:
                show_setup(
                    setup_uri(args.url, args.username, secret),
                    args.url,
                    args.username,
                    True,
                    calendar=args.grant_calendar,
                    profiles=profiles,
                )
            else:
                print(secret)
        return
    logging.disable(logging.CRITICAL)
    try:
        asyncio.run(
            run(
                state,
                [] if args.contacts_only else profiles or args.calendar or ["default"],
                args.allow_delete,
                socket.socket(fileno=args.listen_fd)
                if args.listen_fd is not None
                else None,
            )
        )
    except Exception:  # noqa: BLE001 - never print private connector errors
        raise SystemExit(
            "DAV stopped. Check device enrollment and the private ProtonLite setup."
        ) from None


if __name__ == "__main__":
    main()
