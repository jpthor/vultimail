"""Local protocol for the native ProtonLite backend. No SDK in the MCP worker."""

import json
import os
import re
import socket
import struct
import providers
from providers import GRANTS, SERVICES, address
from pathlib import Path

SOCKET = Path("/var/lib/vultimail-protonlite/adapter.sock")
LIMIT = 8 * 1024 * 1024
REQUEST = LIMIT
LABELS = ("INBOX", "Archive", "Spam", "Trash", "Sent", "Drafts")


def session_name(fingerprint):
    if not re.fullmatch(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})", fingerprint):
        raise ValueError("Use a full GPG fingerprint.")
    return f"protonlite-session.{fingerprint}.gpg"


LOCAL_KEYS = {"uid", "token", "services", "grants", "senders", "folders"}


def validate(cfg):
    if (
        set(cfg) - LOCAL_KEYS
        or not {"uid", "token", "services"} <= set(cfg)
        or not isinstance(cfg.get("grants", []), list)
        or not set(cfg.get("grants", [])).issubset(GRANTS)
        or not isinstance(cfg.get("folders", []), list)
        or not set(cfg.get("folders", [])).issubset(LABELS)
        or "INBOX" not in cfg.get("folders", ["INBOX"])
        or not isinstance(cfg.get("senders", []), list)
        or (
            {"draft", "send"}.intersection(cfg.get("grants", []))
            and not cfg.get("senders")
        )
        or type(cfg["uid"]) is not int
        or cfg["uid"] <= 0
        or not isinstance(cfg["token"], str)
        or len(cfg["token"]) != 64
        or not isinstance(cfg["services"], list)
        or not set(cfg["services"]).issubset(SERVICES)
    ):
        raise ValueError("Invalid ProtonLite configuration.")
    for sender in cfg.get("senders", []):
        address(sender)


def operation_timeout(operation, args):
    # Allow signing, two 10s connect + 45s read attempts and a 30s throttle wait.
    if operation in ("create_contacts", "calendar_invitation", "merge_contact_batch", "undo_contact_batch",
                     "manage_calendar_share", "respond_calendar_share", "reply_all", "schedule_email") or (
        operation == "bound_calendar" and args.get("action") == "calendar_invitation"
    ):
        return 210
    if operation == "contacts" and args.get("export"):
        return 120
    return 40


def contact_diagnostics(operation, args):
    return operation in ("read_contact", "save_contact", "create_contacts") or (
        operation == "contacts" and args.get("records") is True
    )


def call(cfg, operation, **args):
    validate(cfg)
    data = json.dumps([cfg["token"], operation, args]).encode()
    if len(data) > REQUEST:
        raise ValueError()
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(operation_timeout(operation, args) + 5)
        conn.connect(str(SOCKET))
        if hasattr(socket, "SO_PEERCRED"):
            _, uid, _ = struct.unpack(
                "3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            )
        else:
            uid = os.stat(SOCKET).st_uid
        if uid != cfg["uid"]:
            raise PermissionError()
        conn.sendall(data + b"\n")
        with conn.makefile("rb") as stream:
            line = stream.readline(LIMIT + 1)
    if not line.endswith(b"\n") or len(line) > LIMIT:
        raise ValueError()
    result = json.loads(line)
    if result is None and contact_diagnostics(operation, args):
        return {"contact_error": "MissingReply"}
    if not isinstance(result, dict):
        raise ValueError()  # noqa: TRY004 - protocol rejection
    return result


class ProtonLite:
    """Local client for the separately authenticated owner service."""

    backend = "protonlite"
    supported = providers.OPERATIONS

    def __init__(self, cfg):
        validate(cfg)
        self.cfg = cfg

    def dispatch(self, operation, args):
        try:
            return call(self.cfg, operation, **args)
        except TimeoutError:
            if not contact_diagnostics(operation, args):
                raise
            return {"contact_error": "SocketTimeout"}
