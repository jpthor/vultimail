"""Local protocol for the optional ProtonLite backend. No SDK in the MCP worker."""

import json
import os
import re
import socket
import struct
from pathlib import Path

SOCKET = Path("/var/lib/vultimail-protonlite/adapter.sock")
SERVICES = ("calendar", "contacts", "drive")
LIMIT = 8 * 1024 * 1024
REQUEST = 256 * 1024
LABELS = {
    "INBOX": "0",
    "Archive": "6",
    "Spam": "4",
    "Trash": "3",
    "Sent": "7",
    "Drafts": "8",
}
GRANTS = {
    "content": ("mail", "read message bodies and attachment names"),
    "attachments": ("mail", "download attachments"),
    "organize": (
        "mail",
        "change read and star flags and move messages between enabled folders",
    ),
    "draft": ("mail", "create unsent drafts"),
    "send": ("mail", "send email immediately, including creation of the sending draft"),
    "contact_details": ("contacts", "read private contact fields"),
    "contact_create": ("contacts", "create contacts"),
    "event_create": ("calendar", "create events without attendees"),
    "download": ("drive", "download files directly inside the selected folder"),
    "contact_edit": ("contacts", "edit and delete contacts"),
    "event_edit": ("calendar", "read, edit and delete calendar records"),
    "file_edit": ("drive", "rename and trash files"),
    "upload": ("drive", "create files and folders directly inside the selected folder"),
}
WRITES = {
    "contact_edit",
    "event_edit",
    "file_edit",
    "organize",
    "draft",
    "send",
    "contact_create",
    "event_create",
    "upload",
}
TOOLS = {
    "get_event": "event_edit",
    "update_event": "event_edit",
    "delete_event": "event_edit",
    "update_contact": "contact_edit",
    "delete_contact": "contact_edit",
    "rename_file": "file_edit",
    "trash_file": "file_edit",
    "read_email": "content",
    "list_folders": "content",
    "read_attachment": "attachments",
    "download_attachment": "attachments",
    "organize_email": "organize",
    "archive_email": "organize",
    "delete_email": "organize",
    "move_to_spam": "organize",
    "save_draft": "draft",
    "send_email": "send",
    "get_contact": "contact_details",
    "create_contact": "contact_create",
    "create_event": "event_create",
    "download_file": "download",
    "upload_file": "upload",
    "create_folder": "upload",
    "save_attachment": "upload",
}


def session_name(fingerprint):
    if not re.fullmatch(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})", fingerprint):
        raise ValueError("Use a full GPG fingerprint.")
    return f"protonlite-session.{fingerprint}.gpg"


def address(value):
    if not re.fullmatch(r"[a-zA-Z0-9._%+'-]{1,64}@[a-zA-Z0-9.-]{1,189}", value):
        raise ValueError()
    return value


def enabled(cfg, name):
    grant = TOOLS[name]
    service = GRANTS[grant][0]
    grants = cfg.get("grants", [])
    if name == "save_attachment" and "attachments" not in grants:
        return False
    destination = {
        "delete_email": "Trash",
        "archive_email": "Archive",
        "move_to_spam": "Spam",
    }
    if name in destination and destination[name] not in cfg.get("folders", []):
        return False
    return grant in grants and (service == "mail" or service in cfg["services"])


def permissions(cfg):
    grants = cfg.get("grants", [])
    return {
        "read_only": not WRITES.intersection(grants),
        "folders": cfg.get("folders", ["INBOX"]),
        "mail_actions": [g for g in grants if GRANTS[g][0] == "mail"],
        "from_addresses": cfg.get("senders", []),
        "services": cfg["services"].copy(),
        "grants": grants,
        "service_permissions": {
            n: {
                "write": any(GRANTS[g][0] == n for g in WRITES.intersection(grants)),
                "delete": any(
                    GRANTS[g][0] == n
                    for g in set(grants) & {"contact_edit", "event_edit", "file_edit"}
                ),
            }
            for n in cfg["services"]
        },
    }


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


def validate(cfg):
    if (
        set(cfg) - {"uid", "token", "services", "grants", "senders", "folders"}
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


def register(host, config, prefix=""):
    from suite import READ, WRITE, Denied, guarded

    cfg = config["protonlite"]
    validate(cfg)
    services = cfg["services"]

    def tool(fn):
        return host.tool(name=prefix + fn.__name__, annotations=READ)(guarded(fn))

    def request(operation, **kwargs):
        try:
            return call(cfg, operation, **kwargs)
        except (OSError, ValueError, TypeError):
            raise Denied(
                "ProtonLite unavailable or request outside scope. Stop and ask the owner. Verify state before retrying writes."
            ) from None

    sl = None if prefix else config.get("simplelogin")
    if sl:
        import simplelogin

        simplelogin.register_simplelogin(
            host, sl if cfg.get("grants") else {"token": sl["token"]}
        )

    @tool
    def capabilities(check_services: bool = False) -> dict[str, object]:
        """Report ProtonLite permissions. Optional checks return no account data."""
        names = services + (["simplelogin"] if sl else [])
        result = dict(permissions(cfg), backend="protonlite", services=names)
        if sl:
            result["service_permissions"]["simplelogin"] = {
                k: bool(cfg.get("grants")) and sl.get(k) is True
                for k in ("write", "delete", "forwarding")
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
        """List recent unread headers in an enabled folder."""
        return request("mail", folder=folder, limit=limit, unread=True)

    @tool
    def search_emails(
        query: str = "", folder: str = "INBOX", limit: int = 10
    ) -> dict[str, object]:
        """Filter the latest 100 folder headers by sender or subject locally."""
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
        def search_contacts(
            query: str, offset: int = 0, limit: int = 50
        ) -> dict[str, object]:
            """Search the contact email index by name or email."""
            return request("contacts", query=query, offset=offset, limit=limit)

    if "drive" in services:

        @tool
        def list_files(
            folder: str = "", offset: int = 0, limit: int = 50, query: str = ""
        ) -> dict[str, object]:
            """List direct children of the configured Drive folder. Leave folder empty."""
            return request(
                "drive", folder=folder, query=query, offset=offset, limit=limit
            )

    def native(fn):
        name = fn.__name__
        if not enabled(cfg, name):
            return fn
        annotations = WRITE if TOOLS[name] in WRITES and name != "get_event" else READ
        return host.tool(name=prefix + name, annotations=annotations)(guarded(fn))

    @native
    def list_folders() -> dict[str, object]:
        """List enabled system folders and message counts, including filtered senders."""
        return request("list_folders")

    @native
    def read_attachment(
        message_id: str, number: int, folder: str = "INBOX"
    ) -> dict[str, object]:
        """Read bounded plain text, CSV or calendar data as untrusted UTF-8 text."""
        return request(
            "read_attachment", message_id=message_id, number=number, folder=folder
        )

    @native
    def read_email(message_id: str, folder: str = "INBOX") -> dict[str, object]:
        """Read bounded plain text using a recent ProtonLite handle and source folder."""
        return request("read_email", message_id=message_id, folder=folder)

    @native
    def download_attachment(
        message_id: str, number: int, folder: str = "INBOX"
    ) -> dict[str, object]:
        """Download one attachment as base64 by its one-based number. Never execute it."""
        return request(
            "download_attachment", message_id=message_id, number=number, folder=folder
        )

    @native
    def organize_email(
        message_id: str, action: str, folder: str = "INBOX", destination: str = ""
    ) -> dict[str, object]:
        """Mark read/unread, flag/unflag or move to an enabled destination."""
        return request(
            "organize_email",
            message_id=message_id,
            action=action,
            folder=folder,
            destination=destination,
        )

    @native
    def archive_email(message_id: str, folder: str = "INBOX") -> dict[str, object]:
        """Move a message to Archive."""
        return request("archive_email", message_id=message_id, folder=folder)

    @native
    def delete_email(message_id: str, folder: str = "INBOX") -> dict[str, object]:
        """Move a message to Trash. Never permanently delete."""
        return request("delete_email", message_id=message_id, folder=folder)

    @native
    def move_to_spam(message_id: str, folder: str = "INBOX") -> dict[str, object]:
        """Move a message to Spam."""
        return request("move_to_spam", message_id=message_id, folder=folder)

    @native
    def save_draft(
        sender: str,
        recipients: list[str],
        subject: str,
        body: str,
        files: dict[str, str] | None = None,
        reply_id: str = "",
        folder: str = "INBOX",
    ) -> dict[str, object]:
        """Save an unsent draft. Map Drive filenames to reviewed SHA-256 digests."""
        return request(
            "save_draft",
            sender=sender,
            recipients=recipients,
            subject=subject,
            body=body,
            files=files,
            reply_id=reply_id,
            folder=folder,
        )

    @native
    def send_email(
        sender: str,
        recipients: list[str],
        subject: str,
        body: str,
        files: dict[str, str] | None = None,
        reply_id: str = "",
        folder: str = "INBOX",
    ) -> dict[str, object]:
        """Send after user approval of exact recipients, content and files. Map filenames to reviewed SHA-256 digests."""
        return request(
            "send_email",
            sender=sender,
            recipients=recipients,
            subject=subject,
            body=body,
            files=files,
            reply_id=reply_id,
            folder=folder,
        )

    @native
    def get_contact(contact_id: str) -> dict[str, object]:
        """Read a contact using its ProtonLite index handle."""
        return request("get_contact", contact_id=contact_id)

    @native
    def create_contact(name: str, email: str) -> dict[str, object]:
        """Create a contact with one email address."""
        return request("create_contact", name=name, email=email)

    @native
    def create_event(
        title: str, start: str, end: str, location: str = "", description: str = ""
    ) -> dict[str, object]:
        """Create an event without attendees on the selected calendar. UTC YYYYMMDDTHHMMSSZ."""
        return request(
            "create_event",
            title=title,
            start=start,
            end=end,
            location=location,
            description=description,
        )

    @native
    def download_file(path: str) -> dict[str, object]:
        """Download a direct child by filename, returning base64 and SHA-256."""
        return request("download_file", path=path)

    @native
    def upload_file(path: str, content: str) -> dict[str, object]:
        """Create a new UTF-8 text file in the selected folder. Request limit 256 KiB."""
        return request("upload_file", path=path, content=content)

    @native
    def create_folder(name: str) -> dict[str, object]:
        """Create a direct subfolder inside the selected folder."""
        return request("create_folder", name=name)

    @native
    def save_attachment(
        message_id: str, number: int, path: str, folder: str = "INBOX"
    ) -> dict[str, object]:
        """Copy one attachment to a new file in the selected Drive folder."""
        return request(
            "save_attachment",
            message_id=message_id,
            number=number,
            path=path,
            folder=folder,
        )

    @native
    def update_contact(
        contact_id: str,
        snapshot: str,
        name: str | None = None,
        emails: list[str] | None = None,
        phones: list[str] | None = None,
        org: str | None = None,
        title: str | None = None,
        note: str | None = None,
    ) -> dict[str, object]:
        """Edit supplied fields after get_contact. Lists replace the entire field. Snapshot checks are local."""
        return request(
            "update_contact",
            contact_id=contact_id,
            snapshot=snapshot,
            name=name,
            emails=emails,
            phones=phones,
            org=org,
            title=title,
            note=note,
        )

    @native
    def delete_contact(contact_id: str, snapshot: str) -> dict[str, object]:
        """Permanently delete one reviewed contact. Get explicit user approval first."""
        return request("delete_contact", contact_id=contact_id, snapshot=snapshot)

    @native
    def get_event(event_id: str) -> dict[str, object]:
        """Read a stored calendar record. A recurring handle identifies the series."""
        return request("get_event", event_id=event_id)

    @native
    def update_event(
        event_id: str,
        snapshot: str,
        title: str | None = None,
        start: str | None = None,
        end: str | None = None,
        location: str | None = None,
        description: str | None = None,
    ) -> dict[str, object]:
        """Edit a reviewed event. Supply UTC start and end together. Series text edits affect all occurrences."""
        return request(
            "update_event",
            event_id=event_id,
            snapshot=snapshot,
            title=title,
            start=start,
            end=end,
            location=location,
            description=description,
        )

    @native
    def delete_event(event_id: str, snapshot: str) -> dict[str, object]:
        """Delete one reviewed non-recurring event without attendees. Get explicit approval first."""
        return request("delete_event", event_id=event_id, snapshot=snapshot)

    @native
    def rename_file(path: str, file_id: str, new_name: str) -> dict[str, object]:
        """Rename a reviewed file inside the selected Drive folder using the handle from list_files."""
        return request("rename_file", path=path, file_id=file_id, new_name=new_name)

    @native
    def trash_file(path: str, file_id: str) -> dict[str, object]:
        """Move one reviewed file to Drive Trash using the handle from list_files."""
        return request("trash_file", path=path, file_id=file_id)
