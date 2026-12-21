"""Single-owner, serialized ProtonLite reader. Only this process loads the session."""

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


class Reader:
    def __init__(self, client, policy):
        self.client = client
        self.policy = policy

    def dispatch(self, name, args):
        if not isinstance(args, dict):
            raise TypeError()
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
        limit, offset, query = args.get("limit"), args.get("offset", 0), args.get("query", "")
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
        if folder != "INBOX" or type(unread) is not bool:
            raise ValueError()
        blocked = {value.casefold() for value in self.policy["blocked_senders"]}
        rows = self.client.list_messages(label="inbox", unread_only=unread, limit=100)
        messages = []
        for row in rows:
            sender = row.sender.address.casefold()
            if (
                "0" not in row.labels
                or (unread and not row.unread)
                or not re.fullmatch(r"[^\s@<>,;]+@[^\s@<>,;]+", sender)
                or sender in blocked
                or "@" + sender.rsplit("@", 1)[1] in blocked
            ):
                continue
            if query.casefold() not in (sender + " " + row.subject).casefold():
                continue
            messages.append(
                {
                    "From": text(row.sender.address),
                    "Subject": text(row.subject),
                    "Date": dt.datetime.fromtimestamp(row.time, dt.timezone.utc).isoformat(),
                    "unread": bool(row.unread),
                }
            )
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
        rows = self.client.list_events(self.calendar_id(), start=lo, end=hi, limit=limit + 1)
        return {
            "items": [
                {
                    "title": text(e.title),
                    "start_epoch": int(e.start),
                    "end_epoch": int(e.end),
                    "all_day": bool(e.full_day),
                }
                for e in rows[:limit]
            ],
            "more": len(rows) > limit,
        }

    def contacts(self, limit, offset=0, query=""):
        rows = self.client.list_contact_emails()
        return page(
            (
                {"name": text(r["name"]), "email": text(r["email"])}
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
                }
                for r in self.drive_entries()
                if query.casefold() in r["name"].casefold()
            ),
            offset,
            limit,
        )


def restrict_transport(http):
    # The pinned SDK uses this requests session for both reads and token rotation.
    original = http.request
    http.trust_env = False

    def read_request(method, url, **kwargs):
        base = "https://mail.proton.me/api/"
        if not (
            method == "GET"
            and url.startswith(base)
            or method == "POST"
            and url == base + "auth/v4/refresh"
        ):
            raise PermissionError()
        kwargs["allow_redirects"] = False
        response = original(method, url, **kwargs)
        if 300 <= response.status_code < 400:
            raise PermissionError()
        return response

    http.request = read_request


def open_client():
    from protonlite import ProtonMail, __version__

    info = SESSION.lstat()
    if (
        __version__ != "0.4.0"
        or not SESSION.is_file()
        or SESSION.is_symlink()
        or info.st_mode & 0o077
        or info.st_uid != os.getuid()
    ):
        raise PermissionError()
    client = ProtonMail.from_session(session_path=SESSION, timeout=10)
    if not client.api.session.authenticated:
        raise ValueError()
    restrict_transport(client.api._http)
    return client


class Deadline(BaseException):
    """Interrupt SDK pagination even when it catches ordinary exceptions."""


def expired(signum, frame):
    raise Deadline()


class Handler(socketserver.StreamRequestHandler):
    timeout = 3

    def handle(self):
        try:
            line = self.rfile.readline(4098)
            if not line.endswith(b"\n") or len(line) > 4097:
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
        client = open_client()
        if sys.argv[1:] in (["--calendars"], ["--identity"]):
            rows = client.list_calendars() if sys.argv[1] == "--calendars" else []
            print(
                json.dumps(
                    {
                        "account": client.api.session.uid,
                        "calendars": [
                            {"id": c["ID"], "name": text(c.get("Name") or c["ID"])} for c in rows
                        ],
                    }
                )
            )
            return
        policy = json.loads(POLICY.read_text())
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
