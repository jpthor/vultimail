"""Independent, multi-account DAV service for a trusted VPS."""

import argparse
import contextlib
import fcntl
import getpass
import json
import logging
import os
import re
import sqlite3
import sys
import tempfile
import threading
import time
import tomllib
from collections import deque
from dataclasses import dataclass, replace
from pathlib import Path

from waitress import serve

import vultidav_web as web
import vultimail_dav as dav
from deploy import protonlite_service as sdk
from deploy.verification import check_url

VERSION = "0.2.0"
ADDRESS = r"[A-Za-z0-9_.+-]+@[A-Za-z0-9.-]+"
USERNAME = "vultimail"
LABEL = r"[a-z][a-z0-9_-]{0,47}"
TICKET = re.compile(r"/pair/(" + LABEL + r")/([A-Za-z0-9_-]{43})[.]json")


@dataclass(frozen=True)
class Account:
    key: str
    address: str
    origin: str
    profiles: dict

    @property
    def names(self):
        return {alias: name for alias, (_, name) in self.profiles.items()}


def configuration(path):
    data = tomllib.loads(path.read_text())
    origin = dav.origin(data.pop("origin"))
    auth = dav.origin(data.pop("auth_origin")) if "auth_origin" in data else None
    if auth and (
        auth.lower() == origin.lower()
        or origin.lower() != origin
        or auth.lower() != auth
    ):
        raise ValueError("Use separate lowercase HTTPS origins")
    parallel = data.pop("max_parallel", 1)
    port = data.pop("port", 5232)
    users = data.pop("users", {})
    invitations = None
    if "invitations" in data:
        settings = data.pop("invitations")
        sender, key = settings.pop("sender"), settings.pop("public_key")
        if (
            settings
            or not re.fullmatch(ADDRESS, sender)
            or not re.fullmatch("[a-f0-9]{64}", key)
        ):
            raise ValueError("Invalid invitation policy")
        invitations = InvitationPolicy(origin, sender, bytes.fromhex(key), auth)
    if (
        data
        or type(parallel) is not int
        or not 1 <= parallel <= 8
        or type(port) is not int
        or not 1024 <= port <= 65535
        or not isinstance(users, dict)
        or len(users) > 16
        or (not users and not invitations)
    ):
        raise ValueError("Invalid server settings")
    accounts = {}
    seen = set()
    for key, row in users.items():
        user = row.pop("address")
        calendars = row.pop("calendars", [])
        if (
            row
            or not re.fullmatch(LABEL, key)
            or len(user) > 254
            or not re.fullmatch(ADDRESS, user)
            or user.lower() in seen
            or not isinstance(calendars, list)
            or len(calendars) > 8
        ):
            raise ValueError("Invalid account")
        seen.add(user.lower())
        profiles = {}
        for i, cal in enumerate(calendars):
            name, color = cal.pop("name"), cal.pop("color")
            if (
                cal
                or not 1 <= len(name) <= 100
                or not name.isprintable()
                or name != name.strip()
                or not re.fullmatch("[0-9A-Fa-f]{6}", color)
                or any(n == name for _, n in profiles.values())
            ):
                raise ValueError("Invalid calendar")
            profiles["default" if not i else f"calendar-{i + 1}"] = (
                color.upper(),
                name,
            )
        accounts[key] = Account(key, user, origin, profiles)
    return accounts, parallel, port, invitations, auth


@dataclass(frozen=True)
class InvitationPolicy:
    origin: str
    sender: str
    public_key: bytes
    auth: str | None = None

    def verify(self, proof):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        encoded, signature = proof.decode("ascii").split(".")
        data = bytes.fromhex(encoded)
        Ed25519PublicKey.from_public_bytes(self.public_key).verify(
            bytes.fromhex(signature), data
        )
        purpose, origin, sender, address, issued = json.loads(data)
        if (
            purpose != "vultidav-join-v1"
            or sender != self.sender
            or origin != (self.auth or self.origin)
            or type(issued) is not int
            or not 0 <= time.time() - issued < 86400
            or not re.fullmatch(ADDRESS, address)
            or len(address) > 254
        ):
            raise ValueError()
        return address


class Memberships:
    """Only create pending users. No session, calendar or device grants here."""

    def __init__(self, root, accounts, policy):
        self.policy = policy
        self.path = root / ".members.sqlite"
        self.accounts = accounts.copy()
        with contextlib.closing(sqlite3.connect(self.path)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS members (label TEXT PRIMARY KEY, "
                "address TEXT UNIQUE COLLATE NOCASE, origin TEXT)"
            )
            for key, address, origin in db.execute(
                "SELECT label,address,origin FROM members"
            ):
                if (
                    not re.fullmatch(LABEL, key)
                    or not re.fullmatch(ADDRESS, address)
                    or origin != policy.origin
                ):
                    raise ValueError("Invalid membership")
                # Owners may add calendar profiles for the same label and address.
                if key in accounts and accounts[key].address != address:
                    raise ValueError("Account label already reserved")
                accounts.setdefault(key, Account(key, address, origin, {}))
        if len(accounts) > 16 or len(
            {a.address.lower() for a in accounts.values()}
        ) != len(accounts):
            raise ValueError("Account limit or duplicate")

    def accept(self, proof):
        address = self.policy.verify(proof)
        with contextlib.closing(sqlite3.connect(self.path)) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT label FROM members WHERE address=?", (address,)
            ).fetchone()
            if row:
                return row[0]
            for account in self.accounts.values():
                if account.address.lower() == address.lower():
                    # No access is granted. Preconfigured members keep their profiles.
                    return account.key
            used = set(self.accounts) | {
                r[0] for r in db.execute("SELECT label FROM members")
            }
            if len(used) >= 16:
                raise ValueError("Server full")
            key = "family-" + dav.digest(address.lower())[:16]
            if key in used or (self.path.parent / key).exists():
                raise ValueError("Account conflict")
            db.execute(
                "INSERT INTO members VALUES (?,?,?)", (key, address, self.policy.origin)
            )
            db.commit()
            return key

    def join(self, env, start):
        from cryptography.exceptions import InvalidSignature

        if env["REQUEST_METHOD"] != "POST":
            return response(start, "405 Method Not Allowed", ("Allow", "POST"))
        try:
            size = int(env.get("CONTENT_LENGTH") or "0")
            if (
                not 1 <= size <= 4096
                or env.get("CONTENT_TYPE") != "application/octet-stream"
            ):
                raise ValueError()
            data = env["wsgi.input"].read(size)
            if len(data) != size:
                raise ValueError()
            key = self.accept(data)
        except (ValueError, TypeError, InvalidSignature):
            return response(start, "403 Forbidden")
        start("200 OK", [("Cache-Control", "no-store"), ("Content-Type", "text/plain")])
        return [key.encode("ascii")]


class Capacity:
    """FIFO turns between accounts. At most one SDK operation per session."""

    def __init__(self, parallel):
        self.free = parallel
        self.line = deque()
        self.condition = threading.Condition()

    @contextlib.contextmanager
    def turn(self, account):
        # Each account shares one lock across its collections, so it can
        # have only one position in the global queue, even during cold sync.
        with account:
            with self.condition:
                self.line.append(account)
                self.condition.wait_for(lambda: self.free and self.line[0] is account)
                self.line.popleft()
                self.free -= 1
                self.condition.notify_all()
            try:
                yield
            finally:
                with self.condition:
                    self.free += 1
                    self.condition.notify_all()


def binding(account, client):
    identity = sdk.provider.identity(client, calendars=bool(account.profiles))
    if account.address.casefold() not in {s.casefold() for s in identity["senders"]}:
        raise PermissionError("Account mismatch")
    ids = {}
    for alias, name in account.names.items():
        matches = [c["id"] for c in identity["calendars"] if c["name"] == name]
        if len(matches) != 1 or matches[0] in ids.values():
            raise ValueError("Calendar missing or ambiguous")
        ids[alias] = matches[0]
    return {
        "address": account.address,
        "origin": account.origin,
        "names": account.names,
        "user_id": identity["user_id"],
        "ids": ids,
    }


def policy_for(account, saved):
    if (
        saved["address"] != account.address
        or saved["origin"] != account.origin
        or saved["names"] != account.names
        or saved["ids"].keys() != account.names.keys()
        or not saved["user_id"]
    ):
        raise PermissionError("Enrollment mismatch")
    ids = saved["ids"].copy()
    return {
        "user_id": saved["user_id"],
        "calendar_id": ids.pop("default", None),
        "calendars": ids,
        "services": ["contacts", "calendar"] if account.profiles else ["contacts"],
        "grants": [
            g for g in dav.GRANTS if account.profiles or g.startswith("contact_")
        ],
    }


class PhoneDevices(dav.Devices):
    """Route by the account label, then verify the full random device secret."""

    def pair(self, label, url=None, *, profiles, pending=False):
        secret = super().enroll(
            label,
            USERNAME,
            url,
            calendar=bool(profiles),
            aliases=list(profiles),
            pending=pending,
        )
        # QR tickets already have the account label in their URL.
        return secret if url else self.state.name + "." + secret

    def match(self, secret, user=None):
        if user is None:
            profile = super().match(secret)
            if profile:
                profile["basicAuth"]["password"] = (
                    self.state.name + "." + profile["basicAuth"]["password"]
                )
            return profile
        key, sep, password = secret.partition(".")
        if user != USERNAME or not sep or key != self.state.name:
            return None
        return super().match(password, user)


def devices_for(state, policy):
    devices = PhoneDevices(state, managed=True)
    aliases = ["default", *policy["calendars"]] if policy["calendar_id"] else []
    devices.bind({name: sdk.calendar_identity(policy, name) for name in aliases})
    return devices


class Backend:
    def __init__(self, path, policy, pins, capacity):
        self.path = path
        self.policy = policy
        self.calendar_pins = pins
        self.capacity = capacity
        self.lock = threading.Lock()
        self.reader = None
        self.retry_at = 0

    def __call__(self, name, **fields):
        if name not in dav.TOOLS:
            raise PermissionError()
        with self.capacity.turn(self.lock):
            if self.retry_at > time.monotonic():
                raise dav.ConnectorFailure()
            try:
                if self.reader is None:
                    self.reader = sdk.ProtonProvider.from_session(
                        self.path, self.policy
                    )
                if name == "list_contact_records":
                    return sdk.contact_records(self.reader, **fields)
                if name in {"save_contact", "read_contact"}:
                    return self.reader.dispatch(name, fields)
                return sdk.bound_calendar(
                    self.reader,
                    action="calendar" if name == "list_events" else name,
                    identity=fields.pop("calendar_identity"),
                    fields=fields,
                )
            except Exception as exc:  # noqa: BLE001 - do not disclose provider data
                detail = sdk.contact_failure(exc)
                status = detail.get("http")
                if status == 429:
                    retry = max(1, detail.get("retry_after", 60))
                    self.retry_at = time.monotonic() + retry
                    raise dav.DAVFailure(429, "rate-limit", retry) from None
                if self.reader is None:
                    self.retry_at = time.monotonic() + 30
                if status in (409, 412) or detail["contact_error"] == "ContactConflict":
                    raise dav.DAVFailure(412, "conflict") from None
                if (
                    status in (400, 422)
                    or detail["contact_error"] == "ContactValidation"
                ):
                    raise dav.DAVFailure(422, "validation") from None
                raise dav.ConnectorFailure() from None


def private(path):
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if path.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("Use a private state directory")
    return path


def read_policy(account, state):
    session = state / "session.json"
    info = session.lstat()
    if (
        not session.is_file()
        or session.is_symlink()
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise PermissionError("Invalid private state")
    return policy_for(account, json.loads((state / "binding.json").read_text()))


def tenant(account, state, capacity, stack):
    policy = read_policy(account, state)
    devices = devices_for(state, policy)
    backend = Backend(state / "session.json", policy, devices.pins["active"], capacity)
    db = stack.enter_context(
        contextlib.closing(
            sqlite3.connect(state / "names.sqlite", check_same_thread=False)
        )
    )
    return dav.application(backend, db, account.profiles, devices, lazy=True)


def response(start, status, *headers):
    start(status, [("Cache-Control", "no-store"), *headers])
    return [b""]


def router(accounts, apps, memberships=None):
    slots = {key: threading.BoundedSemaphore(2) for key in accounts}

    def route(env, start):
        path = env["PATH_INFO"]
        if path == "/family/join" and memberships is not None:
            return memberships.join(env, start)
        if path.startswith("/pair/"):
            match = TICKET.fullmatch(path)
            if not match or match[1] not in apps:
                return response(start, "404 Not Found")
            key = match[1]
            env["PATH_INFO"] = "/pair/" + match[2] + ".json"
        else:
            username, password = dav.basic_credentials(
                env.get("HTTP_AUTHORIZATION", "")
            )
            key, sep, _ = (password or "").partition(".")
            if username != USERNAME or not sep or key not in apps:
                return response(
                    start,
                    "401 Unauthorized",
                    ("WWW-Authenticate", 'Basic realm="VultiMail"'),
                )
        if key not in slots:
            slots.setdefault(key, threading.BoundedSemaphore(2))
        if not slots[key].acquire(blocking=False):
            return response(start, "503 Service Unavailable", ("Retry-After", "5"))
        try:
            return apps[key](env, start)
        finally:
            slots[key].release()

    return route


def verify(challenge):
    if "captcha" not in challenge.methods or not challenge.token:
        raise PermissionError()
    print(check_url(challenge.web_url))
    input("Complete verification privately, then press Enter. ")
    return challenge.token


def enroll(account, state, *, dynamic=False):
    path = state / "binding.json"
    old = json.loads(path.read_text()) if path.exists() else None
    if old is None and any(state.iterdir()):
        raise PermissionError("Missing account binding")
    if old is not None and (old["address"], old["origin"]) != (
        account.address,
        account.origin,
    ):
        raise PermissionError("Use a new account directory")
    with tempfile.TemporaryDirectory(dir=state) as tmp:
        from protonlite import ProtonMail

        session = Path(tmp) / "session.json"
        print(f"Authorize {account.address} for {account.origin}")
        print("Contacts and selected calendars", *account.names.values(), sep="\n  ")
        client = ProtonMail.login(
            account.address,
            getpass.getpass("Proton password: ").encode(),
            session_path=session,
            timeout=15,
            totp_prompt=lambda: getpass.getpass("Authenticator code: "),
            mailbox_prompt=lambda: getpass.getpass("Mailbox password: "),
            verification_prompt=verify,
            verification_method="captcha",
        )
        try:
            new = binding(account, client)
            if old is not None and (
                old["user_id"] != new["user_id"]
                or any(new["ids"].get(k) != v for k, v in old["ids"].items())
            ):
                raise PermissionError("Account or existing calendar changed")
            if dynamic:
                new["profiles"] = account.profiles
            staged = Path(tmp) / "binding.json"
            staged.write_text(json.dumps(new))
            os.replace(staged, path)
            os.replace(session, state / "session.json")
        except Exception:
            with contextlib.suppress(Exception):
                client.api.logout()
            raise
    print("Enrolled. Approve a browser to pair a phone.")


def member_account(account, state):
    """Restore calendars explicitly chosen for a previously invited account."""
    binding_path = state / "binding.json"
    if (
        not account.profiles
        and binding_path.exists()
        and account.key.startswith("family-")
    ):
        saved = json.loads(binding_path.read_text())
        return replace(account, profiles=saved.get("profiles", {}))
    return account


def approval_binding(account, state):
    policy = read_policy(account, state)
    return sdk.fingerprint(
        "setup",
        account.address,
        account.origin,
        account.profiles,
        policy["user_id"],
        policy["calendar_id"],
        policy["calendars"],
    )


def approve_browser(root, account, auth):
    if not auth:
        raise ValueError("No setup host")
    bound = approval_binding(account, root / account.key)
    print(f"Approve one phone for {account.address} at {auth}.")
    print(
        "Only enter the reference shown on your own browser. Never use one sent by another person."
    )
    code = input("Browser reference: ")
    web.Approvals(root, auth).approve(code, account.key, bound)
    print("Return to the browser within 15 minutes.")


def setup_gateway(root, accounts, apps, capacity, stack, auth, memberships):
    origin = (
        memberships.policy.origin
        if memberships
        else next(iter(accounts.values())).origin
    )
    activation = threading.Lock()

    def resolve(key):
        with activation:
            account = accounts.get(key)
            if not account and memberships:
                # Pick up registrations made since startup without displacing active users.
                with contextlib.closing(sqlite3.connect(memberships.path)) as db:
                    row = db.execute(
                        "SELECT address FROM members WHERE label=? AND origin=?",
                        (key, origin),
                    ).fetchone()
                if row and re.fullmatch(LABEL, key):
                    account = Account(key, row[0], origin, {})
            if not account:
                raise PermissionError()
            state = private(root / key)
            account = member_account(account, state)
            bound = approval_binding(account, state)
            if key not in apps:
                apps[key] = tenant(account, state, capacity, stack)
            return account, bound

    def issue(account, label, phone, aliases):
        state = root / account.key
        devices = PhoneDevices(state, managed=True)
        profiles = {alias: account.profiles[alias] for alias in aliases}
        qr = phone == "pixel"
        secret = devices.pair(
            label, account.origin if qr else None, profiles=profiles, pending=True
        )
        uri = (
            dav.setup_uri(account.origin, USERNAME, account.key + "/" + secret)
            if qr
            else None
        )
        return secret, uri

    return web.gateway(
        auth,
        origin,
        router(accounts, apps),
        web.Approvals(root, auth),
        resolve,
        issue,
        memberships.join if memberships else None,
    )


def run_server(root, accounts, parallel, port, memberships=None, auth=None):
    with contextlib.ExitStack() as stack:
        apps = {}
        capacity = Capacity(parallel)
        for key, account in accounts.items():
            try:
                state = private(root / key)
                if not (state / "session.json").is_file():
                    print(f"{key} awaiting enrollment", file=sys.stderr)
                    continue
                apps[key] = tenant(
                    member_account(account, state), state, capacity, stack
                )
            except Exception:  # noqa: BLE001 - isolate unavailable accounts
                print(f"{key} unavailable, check enrollment", file=sys.stderr)
        print(
            f"{len(apps)} accounts configured for sync, capacity {parallel}",
            file=sys.stderr,
        )
        app = (
            setup_gateway(root, accounts, apps, capacity, stack, auth, memberships)
            if auth
            else router(accounts, apps, memberships)
        )
        serve(
            app,
            listen=f"127.0.0.1:{port}",
            threads=max(4, parallel * 2 + 2),
            max_request_header_size=16384,
            connection_limit=64,
            channel_timeout=60,
            max_request_body_size=2**20,
            expose_tracebacks=False,
        )


def main():
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    parser = argparse.ArgumentParser(prog="vultidav")
    parser.add_argument("--version", action="version", version="vultidav " + VERSION)
    parser.add_argument(
        "--config", type=Path, default=Path("/etc/vultidav/config.toml")
    )
    parser.add_argument("--state", type=Path, default=Path("/var/lib/vultidav"))
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("check", "serve", "enroll", "pair", "revoke", "approve"):
        p = sub.add_parser(command)
        if command in ("enroll", "pair", "revoke", "approve"):
            p.add_argument("user")
        if command in ("pair", "revoke"):
            p.add_argument("device")
        if command == "enroll":
            p.add_argument(
                "--calendar", action="append", nargs=2, metavar=("NAME", "RRGGBB")
            )
            p.add_argument("--approve", action="store_true")
        if command == "pair":
            p.add_argument("--qr", action="store_true")
            p.add_argument("--contacts-only", action="store_true")
    args = parser.parse_args()
    try:
        accounts, parallel, port, invitations, auth = configuration(args.config)
    except (ValueError, AttributeError, TypeError, KeyError, OSError):
        parser.error("Invalid config. Check the file, addresses and calendar names.")
    if args.command == "check":
        # Exercise dynamic imports in the packaged executable without opening
        # a session, binding a port or touching any existing user state.
        import protonlite  # noqa: F401
        import segno  # noqa: F401

        with contextlib.closing(sqlite3.connect(":memory:")) as db:
            dav.application(None, db, {}, dav.Devices(None), background=False)
        print(
            f"Valid configuration. Users = {len(accounts)}, max_parallel = {parallel}."
        )
        return
    if args.command in ("pair", "enroll", "approve") and not all(
        os.isatty(i) for i in (0, 1, 2)
    ):
        parser.error("Use a private owner terminal.")
    if hasattr(args, "device") and not re.fullmatch(LABEL, args.device):
        parser.error("Invalid device label.")
    if os.getuid() == 0:
        parser.error("Run under the dedicated service account.")
    try:
        root = private(args.state)
        with (root / ".server.lock").open("a") as lock:
            if args.command == "serve":
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            memberships = (
                Memberships(root, accounts, invitations) if invitations else None
            )
            if args.command == "serve":
                return run_server(root, accounts, parallel, port, memberships, auth)
            if args.user not in accounts:
                parser.error("Unknown account.")
            account = accounts[args.user]
            state = private(root / account.key)
            account = member_account(account, state)
            if args.command == "approve":
                return approve_browser(root, account, auth)
            if args.command == "enroll":
                with (root / ("." + account.key + ".enroll.lock")).open(
                    "a"
                ) as user_lock:
                    fcntl.flock(user_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    # First enrollments use a private staging directory. Replacing
                    # a session still requires stopping its active worker.
                    if (state / "session.json").exists() or not auth:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    dynamic = bool(
                        memberships and account.key not in memberships.accounts
                    )
                    if args.calendar:
                        if not dynamic or account.profiles or len(args.calendar) > 8:
                            parser.error(
                                "Use --calendar only for a new invited account."
                            )
                        for i, (name, color) in enumerate(args.calendar):
                            if (
                                not 1 <= len(name) <= 100
                                or name.strip() != name
                                or not name.isprintable()
                                or name in account.names.values()
                                or not re.fullmatch("[a-fA-F0-9]{6}", color)
                            ):
                                parser.error("Invalid calendar name or color.")
                            account.profiles[
                                "default" if i == 0 else f"calendar-{i + 1}"
                            ] = (color.upper(), name)
                    if args.approve and not auth:
                        parser.error("Set auth_origin to enable browser setup.")
                    enroll(account, state, dynamic=dynamic)
                    if args.approve:
                        approve_browser(root, account, auth)
                    return
            if args.command == "revoke":
                (state / (args.device + ".device")).unlink()
                return
            policy = read_policy(account, state)
            devices = devices_for(state, policy)
            profiles = {} if args.contacts_only else account.profiles
            secret = devices.pair(
                args.device, account.origin if args.qr else None, profiles=profiles
            )
            if args.qr:
                uri = dav.setup_uri(
                    account.origin, USERNAME, account.key + "/" + secret
                )
                dav.show_setup(
                    uri,
                    account.origin,
                    USERNAME,
                    True,
                    calendar=bool(profiles),
                    profiles=profiles,
                )
            else:
                print(account.origin, USERNAME, secret, sep="\n")
    except BlockingIOError:
        parser.error(
            "Stop the service before enrollment. Only one process may own the state."
        )
    except FileExistsError:
        parser.error("Device label in use. Revoke it or choose a different label.")
    except Exception:  # noqa: BLE001 - never print private login errors
        parser.error(
            "Operation failed. Check permissions, account and unique calendar names."
        )


if __name__ == "__main__":
    main()
