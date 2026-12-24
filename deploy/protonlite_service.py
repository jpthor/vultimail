"""Single-owner, serialized ProtonLite adapter. Only this process loads the session."""

import fcntl
import hashlib
import hmac
import json
import logging
import os
import errno
import re
import signal
import socketserver
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

POLICY = Path("protonlite.json")


def session_path():
    from protonlite import __version__

    if __version__ not in ("0.4.0+jpthor.12", "0.4.0+jpthor.12.vulti1", "0.4.0+jpthor.12.vulti2", "0.4.0+jpthor.12.vulti3", "0.4.0+jpthor.12.vulti4"):
        raise PermissionError(
            "Installed ProtonLite version does not match the service."
        )
    return Path(lite.session_name(Path("protonlite-recipient").read_text()))


class Deadline(BaseException):
    """Interrupt SDK pagination even when it catches ordinary exceptions."""


def expired(signum, frame):
    raise Deadline()


def fingerprint(*parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def calendar_identity(policy, alias):
    selected = policy["calendar_id"] if alias == "default" else policy["calendars"][alias]
    return fingerprint("calendar", policy["user_id"], selected)


def bound_calendar(reader, *, action, fields, identity):
    """Resolve against this process's immutable policy, in the same call as the operation."""
    operation, args = action, fields
    if action == "calendar_invitation":
        operation, args = fields["action"], fields["fields"]
    if operation in {"calendar", "create_event", "save_event"}:
        alias = args.get("calendar", "default")
    elif operation in {"read_event", "update_event", "delete_event"}:
        handle = args["path"] if operation == "read_event" else args["event_id"]
        scope, _ = reader.lookup[handle]
        if not isinstance(scope, tuple) or scope[0] != "calendar":
            raise PermissionError()
        alias = scope[1]
    else:
        raise PermissionError()
    if not hmac.compare_digest(identity, calendar_identity(reader.policy, alias)):
        raise PermissionError()
    if action == "calendar_invitation":
        import calendar_invites

        return calendar_invites.schedule(reader, Deadline, **fields)
    return reader.dispatch(action, fields)


def scoped_dispatch(reader, name, args):
    if name in {"dav_invitation_info", "invite_dav_member", "verify_dav_reply"}:
        import dav_invitations

        return dav_invitations.dispatch(reader, name, args)
    if name == "bound_calendar":
        return bound_calendar(reader, **args)
    if name == "calendar_invitation":
        import calendar_invites

        return calendar_invites.schedule(reader, Deadline, **args)
    # Older MCP workers may silently discard the calendar_identity argument.
    # Only advertise identity support when both processes implement it.
    pins = name == "list_calendars" and args.pop("supports_pins", False) is True
    result = reader.dispatch(name, args)
    if (pins or name == "check_contact_account") and reader.policy.get("user_id"):
        if name == "list_calendars":
            result["identities"] = {
                alias: calendar_identity(reader.policy, alias) for alias in result["calendars"]
            }
        if name == "list_calendars" or result.get("matches") is True:
            result["account_identity"] = fingerprint("account", reader.policy["user_id"])
    return result


def contact_records(reader, page=0, export=False):
    """Keep the authoritative contact inventory separate from the email index."""
    if ("contacts" not in reader.policy["services"]
            or "contact_details" not in reader.policy.get("grants", [])):
        raise PermissionError()
    if type(page) is not int or not 0 <= page <= 2000 or type(export) is not bool:
        raise ValueError()
    size = 50 if export else 500
    url = "/contacts/v4/contacts" + ("/export" if export else "")
    reply = reader.client.api.get(url, params={"Page": page, "PageSize": size})
    rows = reply["Contacts"]
    if not isinstance(rows, list) or len(rows) > size:
        raise ValueError("Invalid contact page")
    result = {"items": []}
    if not export:
        total = reply["Total"]
        if (type(total) is not int or total < 0 or page * size > total
                or len(rows) != min(size, total - page * size)):
            raise ValueError("Incomplete contact inventory")
        result["total"] = total
        result["more"] = (page + 1) * size < total
    cards = reader.client.export_vcards(rows) if export else []
    for index, raw in enumerate(rows):
        entry = {"contact_id": reader.handle("contacts", raw["ID"])}
        if export:
            entry["content"] = cards[index]
        elif any(type(raw.get(k)) is int and raw[k] > 0 for k in ("ModifyTime", "UpdateTime")):
            # Include the whole index row in the hint. No raw provider identifiers
            # or private index fields cross IPC. Never treat this as a write ETag.
            entry["revision"] = fingerprint("contact", raw)
        result["items"].append(entry)
    return result


def contact_failure(exc):
    # Only known exception categories and bounded numeric codes cross IPC.
    kind = type(exc).__name__
    result = {}
    if kind == "ProtonError":
        # These SDK checks run before the write. Other provider failures
        # may have committed and must still trigger reconciliation.
        if exc.args in (("Contact changed.",), ("Record changed. Review it again.",)):
            kind = "ContactConflict"
        elif exc.args in (
            ("Expected vCard with UID, version and name.",),
            ("Nested contact data is unsupported.",),
        ):
            kind = "ContactValidation"
    if kind == "ContactBatchError":
        kind = exc.failure
        done, total = exc.acknowledged, exc.total
        if type(done) is int and type(total) is int and 0 <= done < total <= 10:
            result.update(acknowledged=done, total=total)
            positions = getattr(exc, "unconfirmed", None)
            if (isinstance(positions, list) and len(positions) == total - done
                    and all(type(i) is int and 1 <= i <= total for i in positions)):
                result["unconfirmed"] = positions
    result["contact_error"] = kind if kind in lite.providers.CONTACT_ERRORS else "Unknown"
    status = getattr(exc, "status", None)
    code = getattr(exc, "code", None)
    if type(status) is int and 100 <= status <= 599:
        result["http"] = status
        delay = getattr(exc, "retry_after", None)
        if status == 429 and type(delay) is int and 0 <= delay <= 300:
            result["retry_after"] = delay
    if type(code) is int and 0 <= code <= 999999:
        result["code"] = code
    return result


class Handler(socketserver.StreamRequestHandler):
    timeout = 3

    def handle(self):
        try:
            line = self.rfile.readline(lite.REQUEST + 2)
            if not line.endswith(b"\n") or len(line) > lite.REQUEST + 1:
                return
            token, name, args = json.loads(line)
            reader = self.server.reader
            if not hmac.compare_digest(token, self.server.token):
                return
            if self.server.timed:
                signal.alarm(lite.operation_timeout(name, args))
            inventory = name == "contacts" and args.pop("records", False) is True
            try:
                if inventory:
                    result = contact_records(reader, **args)
                else:
                    result = scoped_dispatch(reader, name, args)
            except (Exception, Deadline) as exc:
                read_throttle = (name in ("contacts", "read_contact", "check_contact_account")
                                 and getattr(exc, "status", None) == 429)
                if not (inventory or read_throttle or name in ("read_contact", "save_contact", "create_contacts")):
                    raise
                result = contact_failure(exc)
                if (inventory or name == "read_contact") and isinstance(exc, TimeoutError):
                    result["contact_error"] = "SocketTimeout"
            finally:
                if self.server.timed:
                    signal.alarm(0)
            encoded = json.dumps(result).encode()
            if len(encoded) >= lite.LIMIT:
                if inventory or name == "read_contact":
                    encoded = b'{"contact_error":"OversizedReply"}'
                else:
                    raise ValueError()
        except (Exception, Deadline):  # noqa: BLE001 - suppress provider details at IPC boundary
            encoded = b"null"
        self.wfile.write(encoded + b"\n")


class Server(socketserver.UnixStreamServer):
    timed = False

    def handle_error(self, request, client_address):
        pass  # Never log session, provider errors or private request data.


def enroll():
    """Owner subprocess. Only anonymous pipes carry login data."""
    from protonlite import ProtonMail
    import verification

    def second_factor():
        print("TOTP", flush=True)
        code = json.loads(sys.stdin.readline())
        if not isinstance(code, str) or not code.isdecimal():
            raise ValueError()
        return code

    username, password, calendars, allow_totp = json.loads(sys.stdin.readline())
    path = session_path()
    if path.exists():
        raise PermissionError("Session already exists.")
    client = ProtonMail.login(
        username,
        password.encode(),
        session_path=path,
        timeout=15,
        verification_prompt=verification.prompt,
        verification_method="captcha",
        verification_rounds=2,
        totp_prompt=second_factor if allow_totp else None,
    )
    print(json.dumps(provider.identity(client, calendars=calendars)), flush=True)


def calendar_inventory(client):
    """Owner terminal only. No event contents or credentials in the result."""
    rows = []
    for cal in client.list_calendars():
        owner = cal.get("Owner")
        if isinstance(owner, dict):
            owner = owner.get("Email")
        if not isinstance(owner, str) or "@" not in owner:
            owner = None
        rows.append({"id": cal["ID"], "name": cal.get("Name") or "(unnamed)", "owner": owner})
    return {"user_id": provider.account_id(client), "calendars": rows}


def main():
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    if os.geteuid() == 0 or Path.cwd().stat().st_mode & 0o077:
        raise PermissionError("Use a non-root owner and a private working directory.")
    if sys.argv[1:] == ["--unlock"]:
        # A read-only decrypt warms the GPG agent. Never refresh the session here.
        provider.open_client(session_path())
        return
    with open("protonlite.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if sys.argv[1:] == ["--enroll"]:
            enroll()
            return
        if sys.argv[1:] == ["--calendar-inventory"]:
            print(json.dumps(calendar_inventory(provider.open_client(session_path()))))
            return
        if sys.argv[1:] in (["--calendars"], ["--identity"]):
            client = provider.open_client(session_path())
            print(
                json.dumps(
                    provider.identity(client, calendars=sys.argv[1] == "--calendars")
                )
            )
            return
        policy = json.loads(POLICY.read_text())
        token = policy.pop("token")
        account = ProtonProvider.from_session(session_path(), policy)
        lite.SOCKET.unlink(missing_ok=True)
        with Server(str(lite.SOCKET), Handler) as server:
            signal.signal(signal.SIGALRM, expired)
            server.timed = True
            server.token = token
            server.reader = account
            os.chmod(lite.SOCKET, 0o666)
            server.serve_forever()


def safe_message(exc):
    # SDK errors may embed arbitrary response bodies, tokens and subprocess arguments.
    if isinstance(exc, ImportError):
        name = exc.name or ""
        if re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_.]{0,79}", name):
            return f"Cannot import {name}."
        return "Dependency import failed."
    if isinstance(exc, OSError) and exc.errno in errno.errorcode:
        return os.strerror(exc.errno)
    if type(exc).__name__ in ("APIError", "VerificationRejected"):
        status = getattr(exc, "status", None)
        code = getattr(exc, "code", None)
        if type(status) is int and 100 <= status <= 599:
            detail = (
                f", Proton code {code}"
                if type(code) is int and 0 <= code < 100000
                else ""
            )
            return f"HTTP {status}{detail}"
    if (
        len(exc.args) == 1
        and isinstance(exc.args[0], str)
        and exc.args[0]
        in {
            "Installed ProtonLite version does not match the service.",
            "Session already exists.",
            "Proton verification was not confirmed.",
            "Proton verification expired.",
            "Use a non-root owner and a private working directory.",
            "Use a full GPG fingerprint.",
            "Proton rejected the username or password.",
            "the server proof did not match; aborting the login",
            "Proton did not return a salt for the primary key",
            "Proton returned no usable key for this account",
        }
    ):
        return exc.args[0]
    return {
        "HumanVerificationRequired": "Proton requires human verification.",
        "TwoFactorRequired": "Proton requires a supported second factor or rejected the code.",
        "CalledProcessError": "A setup subprocess exited unsuccessfully.",
        "TimeoutExpired": "A setup subprocess timed out.",
        "SSLError": "TLS setup failed.",
        "ConnectionError": "Connection failed.",
        "ReadTimeout": "The server did not respond in time.",
    }.get(type(exc).__name__, "Private exception message withheld.")


def diagnostic(exc):
    # No locals, source lines, full paths, exception repr or implicit contexts.
    import traceback

    lines = []
    for _ in range(3):
        lines.append("Traceback (most recent call last):")
        for frame, number in list(traceback.walk_tb(exc.__traceback__))[-10:]:
            code = frame.f_code
            lines.append(
                f"  {Path(code.co_filename).name[:60]}:{number} in {code.co_name[:60]}"
            )
        lines.append(f"{type(exc).__name__[:80]}: {safe_message(exc)}")
        if exc.__cause__ is None:
            break
        exc = exc.__cause__
        lines.append("Caused by")
    return "\n".join(lines)[:6000]


# Keep library warnings and unsolicited SDK stderr out of the diagnostic channel.
report = None
if __name__ == "__main__" and sys.argv[1:] == ["--enroll"]:
    report = os.fdopen(os.dup(2), "w")
    with open(os.devnull, "w") as sink:
        os.dup2(sink.fileno(), 2)

try:
    import lite
    from protonlite_provider import provider
    from protonlite_provider.provider import ProtonProvider

    if __name__ == "__main__":
        main()
except Exception as exc:
    if __name__ != "__main__":
        raise
    if report is not None:
        print(
            "VultiMail enrollment diagnostic",
            diagnostic(exc),
            sep="\n",
            file=report,
            flush=True,
        )
        raise SystemExit(1) from None
    raise SystemExit("ProtonLite unavailable. Check private owner setup.") from None
