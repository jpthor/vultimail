"""Local protocol for the native ProtonLite backend. No SDK in the MCP worker."""

import json
import os
import re
import socket
import struct
import providers
from providers import GRANTS, SERVICES, address, permissions as permissions
from pathlib import Path

SOCKET = Path("/var/lib/vultimail-protonlite/adapter.sock")
LIMIT = 8 * 1024 * 1024
REQUEST = LIMIT
LABELS = ("INBOX", "Archive", "Spam", "Trash", "Sent", "Drafts")


def session_name(fingerprint):
    if not re.fullmatch(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})", fingerprint):
        raise ValueError("Use a full GPG fingerprint.")
    return f"protonlite-session.{fingerprint}.gpg"


def health(cfg):
    status = {}
    for name in ["mail", *cfg["services"]]:
        try:
            if name == "mail":
                call(cfg, "mail", folder="INBOX", limit=1, unread=True)
            else:
                call(cfg, "probe", service=name)
            state = "connected"
        except (OSError, ValueError, TypeError):
            state = "unavailable"
        status["protonlite_" + name] = state
    return status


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


def call(cfg, operation, **args):
    validate(cfg)
    data = json.dumps([cfg["token"], operation, args]).encode()
    if len(data) > REQUEST:
        raise ValueError()
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(45)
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
        return call(self.cfg, operation, **args)
