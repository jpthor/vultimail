"""Single-owner, serialized ProtonLite adapter. Only this process loads the session."""

import base64
from collections import OrderedDict
import hashlib
import secrets
import datetime as dt
import fcntl
import hmac
import json
import logging
import os
import re
import signal
import socketserver
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lite

SESSION = Path("protonlite-session.json")
POLICY = Path("protonlite.json")


def text(value, limit=400):
    if not isinstance(value, str):
        raise TypeError()
    return re.sub(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", "", value)[:limit]


def window(value):
    if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", value):
        raise ValueError()
    when = dt.datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)
    return int(when.timestamp())


def safe_root(path):
    if (
        not isinstance(path, str)
        or len(path) > 512
        or text(path, 512) != path
        or any(p in {"", ".", ".."} for p in path.split("/"))
        or "\\" in path
    ):
        raise ValueError()
    return path


def page(rows, offset, limit):
    items = []
    for i, row in enumerate(rows):
        if i >= offset + limit:
            return {"items": items, "more": True}
        if i >= offset:
            items.append(row)
    return {"items": items, "more": False}


MAX_BYTES = 5 * 1024 * 1024


def field(value, size=400):
    if not value or text(value, size) != value:
        raise ValueError()
    return value


def filename(value):
    if "/" in safe_root(value) or value.strip() != value:
        raise ValueError()
    return value


def times(args):
    start, end = [
        dt.datetime.fromtimestamp(window(args[k]), dt.timezone.utc)
        for k in ("start", "end")
    ]
    if not dt.timedelta() < end - start <= dt.timedelta(days=31):
        raise ValueError()
    return start, end


class Reader:
    def __init__(self, client, policy):
        self.client = client
        self.policy = policy
        self.handles = OrderedDict()
        self.lookup = {}

    def handle(self, scope, ident):
        if not re.fullmatch("[A-Za-z0-9_=-]{1,512}", ident):
            raise ValueError()
        pair = (scope, ident)
        if pair in self.handles:
            self.handles.move_to_end(pair)
            return self.handles[pair]
        token = secrets.token_urlsafe(24)
        self.handles[pair] = token
        self.lookup[token] = pair
        if len(self.handles) > 4096:
            del self.lookup[self.handles.popitem(last=False)[1]]
        return token

    def resolve(self, scope, token):
        actual, ident = self.lookup[token]
        if scope != actual:
            raise PermissionError()
        return ident

    def allowed(self, row, folder):
        sender = row.sender.address.casefold()
        blocked = {value.casefold() for value in self.policy["blocked_senders"]}
        return (
            folder in self.policy.get("folders", ["INBOX"])
            and lite.LABELS[folder] in row.labels
            and re.fullmatch(r"[^\s@<>,;]+@[^\s@<>,;]+", sender)
            and sender not in blocked
            and "@" + sender.rsplit("@", 1)[1] not in blocked
        )

    def message(self, folder, token, decrypt=False):
        ident = self.resolve(folder, token)
        row = self.client.read_message(ident, decrypt=decrypt)
        if row.id != ident or not self.allowed(row, folder):
            raise PermissionError()
        return row

    def attachment(self, args):
        folder = args["folder"]
        row = self.message(folder, args["message_id"])
        number = args["number"]
        if type(number) is not int or not 1 <= number <= len(row.attachments):
            raise ValueError()
        ident = row.attachments[number - 1]["ID"]
        if not re.fullmatch("[A-Za-z0-9_=-]{1,512}", ident):
            raise ValueError()
        return self.client.get_attachment(
            row.id,
            attachment_id=ident,
            required_label=lite.LABELS[folder],
            size_limit=MAX_BYTES,
        )

    def organize(self, name, args):
        folder = args["folder"]
        ids = [self.message(folder, args["message_id"]).id]
        moves = {
            "delete_email": "Trash",
            "move_to_spam": "Spam",
            "archive_email": "Archive",
        }
        action = "move" if name in moves else args["action"]
        if action == "move":
            dest = moves.get(name, args.get("destination"))
            if (
                dest == folder
                or dest not in self.policy.get("folders", ["INBOX"])
                or dest in ("Drafts", "Sent")
            ):
                raise ValueError()
            count = self.client.apply_label(lite.LABELS[dest], ids)
        elif action in ("flag", "unflag"):
            apply = (
                self.client.apply_label
                if action == "flag"
                else self.client.remove_label
            )
            count = apply("10", ids)
        elif action in ("read", "unread"):
            mark = (
                self.client.mark_read if action == "read" else self.client.mark_unread
            )
            count = mark(ids)
        else:
            raise ValueError()
        if count != 1:
            raise ValueError()
        return {"accepted": True}

    def download(self, path):
        if not lite.enabled(self.policy, "download_file"):
            raise PermissionError()
        path = filename(path)
        matches = [
            r for r in self.drive_entries() if r["name"] == path and r["type"] == "file"
        ]
        if len(matches) != 1 or not matches[0].get("revision_id"):
            raise ValueError()
        revision = matches[0]["revision_id"]
        return self.client.drive().download(
            self.policy["drive_root"] + "/" + path,
            size_limit=MAX_BYTES,
            expected_revision=revision,
        )

    def compose(self, name, args):
        sender = lite.address(args["sender"])
        recipients = args["recipients"]
        if (
            sender not in self.policy["senders"]
            or not isinstance(recipients, list)
            or not 1 <= len(recipients) <= 25
        ):
            raise ValueError()
        recipients = [lite.address(r) for r in recipients]
        subject = field(args["subject"])
        body = args["body"]
        if not isinstance(body, str) or "\x00" in body or len(body.encode()) > 100000:
            raise ValueError()
        reply = args.get("reply_id")
        parent = self.message(args["folder"], reply).id if reply else ""
        files = args.get("files") or {}
        if not isinstance(files, dict) or len(files) > 10:
            raise ValueError()
        attachments = []
        total = len(body.encode())
        for path, digest in files.items():
            _, _, data = self.download(path)
            total += 4 * ((len(data) + 2) // 3)
            if total > MAX_BYTES or hashlib.sha256(data).hexdigest() != digest:
                raise ValueError()
            attachments.append(
                {"name": path, "mime": "application/octet-stream", "data": data}
            )
        draft = name == "save_draft"
        submit = self.client.save_draft if draft else self.client.send
        submit(
            to=recipients,
            from_address=sender,
            subject=subject,
            body=body,
            parent_id=parent,
            attachments=attachments,
        )
        return {"saved" if draft else "sent": True}

    def contact(self, name, args):
        ident = self.resolve("contacts", args["contact_id"])
        row, snapshot = self.client.review_contact(ident)
        if row.id != ident or not snapshot:
            raise ValueError()
        if name == "get_contact":
            return dict(
                {
                    k: getattr(row, k)
                    for k in ("name", "emails", "phones", "org", "title", "note")
                },
                snapshot=snapshot,
            )
        if args["snapshot"] != snapshot:
            raise ValueError()
        if name == "delete_contact":
            if not self.client.remove_contact(ident, expected_snapshot=snapshot):
                raise ValueError()
            return {"deleted": True}
        changes = {}
        for key in ("name", "org", "title", "note", "emails", "phones"):
            value = args.get(key)
            if value is None:
                continue
            if key in ("emails", "phones"):
                if not isinstance(value, list) or len(value) > 50:
                    raise ValueError()
                changes[key] = [
                    lite.address(v) if key == "emails" else field(v) for v in value
                ]
            else:
                changes[key] = (
                    field(value, 4000) if value != "" or key == "name" else ""
                )
        if not changes:
            raise ValueError()
        self.client.update_contact(ident, expected_snapshot=snapshot, **changes)
        return {"updated": True}

    def event(self, name, args):
        calendar = self.calendar_id()
        ident = self.resolve("calendar", args["event_id"])
        row, snapshot = self.client.review_event(calendar, ident)
        if row.id != ident or not snapshot:
            raise ValueError()
        recurring = bool(row.rrule or row.recurrence_id is not None or row.exdates)
        if name == "get_event":
            return {
                "title": row.title,
                "location": row.location,
                "description": row.description,
                "start_epoch": row.start,
                "end_epoch": row.end,
                "all_day": row.full_day,
                "recurring": recurring,
                "attendees": row.num_attendees,
                "snapshot": snapshot,
            }
        if args["snapshot"] != snapshot:
            raise ValueError()
        if name == "delete_event":
            if (
                recurring
                or row.num_attendees
                or not self.client.delete_event(
                    calendar, ident, expected_snapshot=snapshot
                )
            ):
                raise ValueError()
            return {"deleted": True}
        changes = {}
        for key in ("title", "location", "description"):
            if args.get(key) is not None:
                value = args[key]
                changes["summary" if key == "title" else key] = (
                    field(value, 4000) if value != "" or key == "title" else ""
                )
        if args.get("start") is not None or args.get("end") is not None:
            if recurring or row.full_day or row.num_attendees:
                raise ValueError()
            changes["start"], changes["end"] = times(args)
        if not changes:
            raise ValueError()
        self.client.update_event(calendar, ident, expected_snapshot=snapshot, **changes)
        return {"updated": True}

    def file_handle(self, row):
        if (
            not lite.enabled(self.policy, "rename_file")
            or row["type"] != "file"
            or not row.get("link_id")
            or not row.get("revision_id")
        ):
            return {}
        scope = ("drive", row["name"], row["revision_id"])
        return {"file_id": self.handle(scope, row["link_id"])}

    def change_file(self, name, args):
        path = filename(args["path"])
        rows = self.drive_entries()
        matches = [r for r in rows if r["name"] == path]
        if (
            len(matches) != 1
            or not args["file_id"]
            or self.file_handle(matches[0]).get("file_id") != args["file_id"]
        ):
            raise ValueError()
        full = self.policy["drive_root"] + "/" + path
        guard = dict(
            expected_link=matches[0]["link_id"],
            expected_revision=matches[0]["revision_id"],
        )
        if name == "trash_file":
            self.client.drive().trash(full, **guard)
            return {"trashed": True}
        target = filename(args["new_name"])
        if any(r["name"].casefold() == target.casefold() for r in rows):
            raise ValueError()
        self.client.drive().rename(full, target, **guard)
        return {"renamed": True}

    def native(self, name, args):
        if not lite.enabled(self.policy, name):
            raise PermissionError()
        if name == "list_folders":
            rows = self.client.api.get("/mail/v4/messages/count")["Counts"]
            counts = {
                r["LabelID"]: {
                    "MESSAGES": str(int(r["Total"])),
                    "UNSEEN": str(int(r["Unread"])),
                }
                for r in rows
                if "Total" in r and "Unread" in r
            }
            return {
                "folders": [
                    {"folder": folder, "counts": counts.get(lite.LABELS[folder], {})}
                    for folder in self.policy.get("folders", ["INBOX"])
                ]
            }
        if name == "read_attachment":
            title, mime, data = self.attachment(args)
            mime = mime.partition(";")[0].lower().strip()
            if (
                mime not in ("text/plain", "text/calendar", "text/csv")
                or len(data) > MAX_BYTES
            ):
                raise ValueError()
            body = data.decode("utf-8-sig")
            return {
                "name": text(title),
                "type": mime,
                "body": body[:12000],
                "truncated": len(body) > 12000,
            }
        if name == "read_email":
            row = self.message(args["folder"], args["message_id"], decrypt=True)
            body = row.text
            return {
                "From": text(row.sender.address),
                "Subject": text(row.subject),
                "body": body[:12000],
                "truncated": len(body) > 12000,
                "attachments": [
                    {"number": i, "name": text(a.get("Name", ""))}
                    for i, a in enumerate(row.attachments, 1)
                ],
            }
        if lite.TOOLS[name] == "organize":
            return self.organize(name, args)
        if name in ("save_draft", "send_email"):
            return self.compose(name, args)
        if name in ("get_contact", "update_contact", "delete_contact"):
            return self.contact(name, args)
        if name in ("get_event", "update_event", "delete_event"):
            return self.event(name, args)
        if name in ("rename_file", "trash_file"):
            return self.change_file(name, args)
        if name == "create_contact":
            self.client.create_contact(
                name=field(args["name"]), emails=[lite.address(args["email"])]
            )
            return {"created": True}
        if name == "create_event":
            start, end = times(args)
            result = self.client.create_event(
                self.calendar_id(),
                summary=field(args["title"]),
                start=start,
                end=end,
                location=field(args.get("location") or " ").strip(),
                description=field(args.get("description") or " ", 4000).strip(),
            )
            if not result.get("id"):
                raise ValueError()
            return {"created": True}
        if name in ("download_attachment", "download_file"):
            title, mime, data = (
                self.attachment(args)
                if name == "download_attachment"
                else self.download(args["path"])
            )
            if len(data) > MAX_BYTES:
                raise ValueError()
            return {
                "name": text(title),
                "type": text(mime),
                "base64": base64.b64encode(data).decode(),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        if name in ("upload_file", "save_attachment", "create_folder"):
            path = filename(args["name" if name == "create_folder" else "path"])
            if any(
                r["name"].casefold() == path.casefold() for r in self.drive_entries()
            ):
                raise ValueError()
            root = self.policy["drive_root"]
            if name == "create_folder":
                self.client.drive().create_folder(root, path)
            else:
                data = (
                    self.attachment(args)[2]
                    if name == "save_attachment"
                    else args["content"].encode()
                )
                if not 0 < len(data) <= MAX_BYTES:
                    raise ValueError()
                self.client.drive().upload(
                    root,
                    path,
                    data,
                    "application/octet-stream"
                    if name == "save_attachment"
                    else "text/plain",
                )
            return {"created": True}
        raise ValueError()

    def dispatch(self, name, args):
        if not isinstance(args, dict):
            raise TypeError()
        if name in lite.TOOLS:
            return self.native(name, args)
        if name == "probe":
            service = args["service"]
            if service not in self.policy["services"]:
                raise ValueError()
            if service == "calendar":
                self.calendar_id()
            elif service == "contacts":
                self.client.list_contact_emails()
            elif service == "drive":
                self.drive_entries()
            else:
                raise ValueError()
            return {"ok": True}
        operations = {
            "mail": self.mail,
            "calendar": self.calendar,
            "contacts": self.contacts,
            "drive": self.drive,
        }
        if name != "mail" and name not in self.policy["services"]:
            raise ValueError()
        limit, offset, query = (
            args.get("limit"),
            args.get("offset", 0),
            args.get("query", ""),
        )
        if (
            type(limit) is not int
            or not 1 <= limit <= 50
            or type(offset) is not int
            or not 0 <= offset <= 100000
            or not isinstance(query, str)
            or len(query) > 160
        ):
            raise ValueError()
        return operations[name](**args)

    def mail(self, folder, limit, unread, query=""):
        if (
            folder not in self.policy.get("folders", ["INBOX"])
            or type(unread) is not bool
        ):
            raise ValueError()
        rows = self.client.list_messages(
            label=folder.lower(), unread_only=unread, limit=100
        )
        messages = []
        for row in rows:
            if not self.allowed(row, folder) or (unread and not row.unread):
                continue
            sender = row.sender.address.casefold()
            if query.casefold() not in (sender + " " + row.subject).casefold():
                continue
            messages.append(
                {
                    "From": text(row.sender.address),
                    "Subject": text(row.subject),
                    "Date": dt.datetime.fromtimestamp(
                        row.time, dt.timezone.utc
                    ).isoformat(),
                    "unread": bool(row.unread),
                }
            )
            if set(self.policy.get("grants", [])) & {
                "content",
                "organize",
                "draft",
                "send",
                "attachments",
            }:
                messages[-1]["message_id"] = self.handle(folder, row.id)
            if len(messages) == limit:
                break
        return {"messages": messages, "recent_only": True}

    def calendar_id(self):
        selected = self.policy["calendar_id"]
        if not re.fullmatch(r"[A-Za-z0-9_=-]{1,512}", selected) or not any(
            row["ID"] == selected for row in self.client.list_calendars()
        ):
            raise ValueError()
        return selected

    def calendar(self, start, end, limit):
        lo, hi = window(start), window(end)
        if not 0 < hi - lo <= 31 * 86400:
            raise ValueError()
        rows = self.client.list_events(
            self.calendar_id(), start=lo, end=hi, limit=limit + 1
        )
        return {
            "items": [
                {
                    "title": text(e.title),
                    "start_epoch": int(e.start),
                    "end_epoch": int(e.end),
                    "all_day": bool(e.full_day),
                    **(
                        {"event_id": self.handle("calendar", e.id)}
                        if lite.enabled(self.policy, "get_event")
                        else {}
                    ),
                }
                for e in rows[:limit]
            ],
            "more": len(rows) > limit,
        }

    def contacts(self, limit, offset=0, query=""):
        rows = self.client.list_contact_emails()
        return page(
            (
                {
                    "name": text(r["name"]),
                    "email": text(r["email"]),
                    **(
                        {"contact_id": self.handle("contacts", r["contact_id"])}
                        if lite.enabled(self.policy, "get_contact")
                        else {}
                    ),
                }
                for r in rows
                if query.casefold() in (r["name"] + " " + r["email"]).casefold()
            ),
            offset,
            limit,
        )

    def drive_entries(self):
        return self.client.drive().list_folder(safe_root(self.policy["drive_root"]))

    def drive(self, limit, folder="", offset=0, query=""):
        if folder != "":
            raise ValueError()
        return page(
            (
                {
                    "name": text(r["name"]),
                    "collection": r["type"] == "folder",
                    "bytes": int(r["size"]),
                    **self.file_handle(r),
                }
                for r in self.drive_entries()
                if query.casefold() in r["name"].casefold()
            ),
            offset,
            limit,
        )


def restrict_transport(http, grants=()):
    # The pinned SDK uses this requests session for both reads and token rotation.
    original = http.request
    http.trust_env = False

    allowed = [("POST", "auth/v4/refresh")]
    ident = "[A-Za-z0-9_=-]{1,512}"
    if "organize" in grants:
        allowed.append(("PUT", "mail/v4/messages/(read|unread|label|unlabel)"))
    if "draft" in grants or "send" in grants:
        allowed.append(("POST", "mail/v4/(messages|attachments)"))
    if "send" in grants:
        allowed.append(("POST", f"mail/v4/messages/{ident}"))
    if "contact_create" in grants:
        allowed.append(("POST", "contacts/v4/contacts"))
    if "contact_edit" in grants:
        allowed.append(("PUT", f"contacts/v4/contacts/{ident}"))
    if "file_edit" in grants:
        allowed.extend(
            [
                ("PUT", f"drive/shares/{ident}/links/{ident}/rename"),
                ("POST", f"drive/shares/{ident}/folders/{ident}/trash_multiple"),
            ]
        )
    if "event_create" in grants or "event_edit" in grants:
        allowed.append(("PUT", f"calendar/v1/{ident}/events/sync"))
    if "upload" in grants:
        allowed.extend(
            [
                ("POST", f"drive/shares/{ident}/(files|folders)"),
                ("POST", "drive/blocks"),
                ("PUT", f"drive/shares/{ident}/files/{ident}/revisions/{ident}"),
            ]
        )

    def scoped_request(method, url, **kwargs):
        base = "https://mail.proton.me/api/"
        if not url.startswith(base) or (
            method != "GET"
            and not any(
                method == verb and re.fullmatch(route, url[len(base) :])
                for verb, route in allowed
            )
        ):
            raise PermissionError()
        kwargs["allow_redirects"] = False
        response = original(method, url, **kwargs)
        if 300 <= response.status_code < 400:
            raise PermissionError()
        return response

    http.request = scoped_request


def session_path():
    return Path(lite.session_name(Path("protonlite-recipient").read_text()))


def protect(fingerprint):
    from protonlite.api import read_session, write_session

    target = Path(lite.session_name(fingerprint))
    if target.exists() or target.is_symlink():
        raise PermissionError()
    original = read_session(SESSION)
    write_session(original, target)
    try:
        if read_session(target) != original:
            raise PermissionError()
    except Exception:
        target.unlink(missing_ok=True)
        raise
    SESSION.unlink()


def open_client(grants=()):
    from protonlite import ProtonMail, __version__

    path = session_path()
    info = path.lstat()
    if (
        __version__ != "0.4.0+jpthor.2"
        or not path.is_file()
        or path.is_symlink()
        or info.st_mode & 0o077
        or info.st_uid != os.getuid()
    ):
        raise PermissionError()
    client = ProtonMail.from_session(session_path=path, timeout=10)
    if not client.api.session.authenticated:
        raise ValueError()
    restrict_transport(client.api._http, grants)
    return client


class Deadline(BaseException):
    """Interrupt SDK pagination even when it catches ordinary exceptions."""


def expired(signum, frame):
    raise Deadline()


class Handler(socketserver.StreamRequestHandler):
    timeout = 3

    def handle(self):
        try:
            line = self.rfile.readline(lite.REQUEST + 2)
            if not line.endswith(b"\n") or len(line) > lite.REQUEST + 1:
                return
            token, name, args = json.loads(line)
            reader = self.server.reader
            if not hmac.compare_digest(token, reader.policy["token"]):
                return
            if self.server.timed:
                signal.alarm(40)
            try:
                result = reader.dispatch(name, args)
            finally:
                if self.server.timed:
                    signal.alarm(0)
            encoded = json.dumps(result).encode()
            if len(encoded) >= lite.LIMIT:
                raise ValueError()
        except (Exception, Deadline):  # noqa: BLE001 - suppress provider details at IPC boundary
            encoded = b"null"
        self.wfile.write(encoded + b"\n")


class Server(socketserver.UnixStreamServer):
    timed = False

    def handle_error(self, request, client_address):
        pass  # Never log session, provider errors or private request data.


def main():
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    if os.geteuid() == 0 or Path.cwd().stat().st_mode & 0o077:
        raise PermissionError()
    with open("protonlite.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if len(sys.argv) == 3 and sys.argv[1] == "--protect":
            protect(sys.argv[2])
            return
        if sys.argv[1:] in (["--calendars"], ["--identity"]):
            client = open_client()
            rows = client.list_calendars() if sys.argv[1] == "--calendars" else []
            print(
                json.dumps(
                    {
                        "account": client.api.session.uid,
                        "calendars": [
                            {"id": c["ID"], "name": text(c.get("Name") or c["ID"])}
                            for c in rows
                        ],
                    }
                )
            )
            return
        policy = json.loads(POLICY.read_text())
        client = open_client(policy.get("grants", []))
        if client.api.session.uid != policy["account"]:
            raise ValueError()
        lite.SOCKET.unlink(missing_ok=True)
        with Server(str(lite.SOCKET), Handler) as server:
            signal.signal(signal.SIGALRM, expired)
            server.timed = True
            server.reader = Reader(client, policy)
            os.chmod(lite.SOCKET, 0o666)
            server.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001 - keep private startup errors out of logs
        raise SystemExit("ProtonLite unavailable. Check private owner setup.") from None
