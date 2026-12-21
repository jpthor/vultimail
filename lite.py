"""Local protocol for the optional metadata-only backend. No SDK in the MCP worker."""

import json
import os
import socket
import struct
from pathlib import Path

SOCKET = Path("/var/lib/vultimail-protonlite/adapter.sock")
SERVICES = ("calendar", "contacts", "drive")
LIMIT = 512 * 1024


def validate(cfg):
    if (
        set(cfg) != {"uid", "token", "services"}
        or type(cfg["uid"]) is not int
        or cfg["uid"] <= 0
        or not isinstance(cfg["token"], str)
        or len(cfg["token"]) != 64
        or not isinstance(cfg["services"], list)
        or not set(cfg["services"]).issubset(SERVICES)
    ):
        raise ValueError("Invalid ProtonLite configuration.")


def call(cfg, operation, **args):
    validate(cfg)
    data = json.dumps([cfg["token"], operation, args]).encode()
    if len(data) > 4096:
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


def register(host, config):
    from suite import READ, Denied, guarded

    cfg = config["protonlite"]
    validate(cfg)
    services = cfg["services"]

    def tool(fn):
        return host.tool(annotations=READ)(guarded(fn))

    def request(operation, **kwargs):
        try:
            return call(cfg, operation, **kwargs)
        except (OSError, ValueError, TypeError):
            raise Denied(
                "ProtonLite unavailable or request outside read scope. Stop and ask the owner."
            ) from None

    sl = config.get("simplelogin")
    if sl:
        import simplelogin

        simplelogin.register_simplelogin(host, {"token": sl["token"]})

    @tool
    def capabilities(check_services: bool = False) -> dict[str, object]:
        """Report the selected read-only backend. Optional checks return no account data."""
        names = services + (["simplelogin"] if sl else [])
        result = {
            "backend": "protonlite",
            "read_only": True,
            "folders": ["INBOX"],
            "mail_actions": [],
            "from_addresses": [],
            "services": names,
            "service_permissions": {n: {"write": False, "delete": False} for n in names},
        }
        if check_services:
            status = {n: "disabled" for n in (*SERVICES, "simplelogin")}
            for name in services:
                try:
                    request("probe", service=name)
                    status[name] = "connected"
                except Denied:
                    status[name] = "unavailable"
            if sl:
                try:
                    simplelogin.call(sl, "simplelogin_stats", {})
                    status["simplelogin"] = "connected"
                except Denied:
                    status["simplelogin"] = "unavailable"
            result["status"] = status
        return result

    @tool
    def list_unread_emails(folder: str = "INBOX", limit: int = 10) -> dict[str, object]:
        """List recent unread INBOX headers only. No bodies, attachments or IMAP cursors."""
        return request("mail", folder=folder, limit=limit, unread=True)

    @tool
    def search_emails(query: str = "", folder: str = "INBOX", limit: int = 10) -> dict[str, object]:
        """Filter the latest 100 INBOX headers by sender or subject locally."""
        return request("mail", folder=folder, limit=limit, unread=False, query=query)

    if "calendar" in services:

        @tool
        def list_events(start: str, end: str, limit: int = 50) -> dict[str, object]:
            """Selected calendar summaries. UTC YYYYMMDDTHHMMSSZ, up to 31 days. Not a free/busy check."""
            return request("calendar", start=start, end=end, limit=limit)

    if "contacts" in services:

        @tool
        def list_contacts(offset: int = 0, limit: int = 50) -> dict[str, object]:
            """List contact email index entries, not complete vCards."""
            return request("contacts", offset=offset, limit=limit)

        @tool
        def search_contacts(query: str, offset: int = 0, limit: int = 50) -> dict[str, object]:
            """Search the contact email index by name or email."""
            return request("contacts", query=query, offset=offset, limit=limit)

    if "drive" in services:

        @tool
        def list_files(
            folder: str = "", offset: int = 0, limit: int = 50, query: str = ""
        ) -> dict[str, object]:
            """List direct children of the configured Drive folder. Leave folder empty."""
            return request("drive", folder=folder, query=query, offset=offset, limit=limit)
