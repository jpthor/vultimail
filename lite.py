"""Local protocol for the native ProtonLite backend. No SDK in the MCP worker."""

import json
import os
import re
import socket
import struct
import time
from functools import wraps
import native
from pathlib import Path

SOCKET = Path("/var/lib/vultimail-protonlite/adapter.sock")
SERVICES = ("calendar", "contacts", "drive")
LIMIT = 8 * 1024 * 1024
REQUEST = LIMIT
LABELS = {
    "INBOX": "0",
    "Archive": "6",
    "Spam": "4",
    "Trash": "3",
    "Sent": "7",
    "Drafts": "8",
}
GRANTS = {
    "groups": ("contacts", "manage contact groups"),
    "tree_write": ("drive", "manage directories, recovery and snapshots"),
    "shares": ("drive", "publish copies to approved destinations"),
    "empty_trash": ("mail", "empty reviewed Trash messages"),
    "empty_spam": ("mail", "empty reviewed Spam messages"),
    "folders": ("mail", "manage custom labels and folders"),
    "rsvp": (
        "calendar",
        "respond to invitations and check approved addresses' availability",
    ),
    "tree": ("drive", "access descendants of the selected folder"),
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
    "groups",
    "tree_write",
    "shares",
    "empty_trash",
    "empty_spam",
    "folders",
    "rsvp",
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
    "search_files": "tree",
    "copy_file": "upload",
    "search_events": "event_edit",
    "list_calendars": "event_edit",
    "find_duplicate_contacts": "contact_details",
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


TOOLS.update({name: grant for name, (grant, _) in native.TOOLS.items()})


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
    if grant in ("tree_write", "shares") and not {
        "tree",
        "file_edit",
        "upload",
        "download",
    }.issubset(grants):
        return False
    if name == "copy_file" and "download" not in grants:
        return False
    if name == "save_attachment" and "attachments" not in grants:
        return False
    destination = {
        "empty_trash": "Trash",
        "empty_spam": "Spam",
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
        query: str = "",
        folder: str = "INBOX",
        limit: int = 10,
        after_id: str = "",
        page: int = 0,
        offset: int = 0,
        full_text: bool = False,
    ) -> dict[str, object]:
        """Search sender or subject, optionally decrypted bodies in batches of ten. Use next_offset within the same page before advancing page.
        Poll with a returned cursor as after_id and no query, offset or page."""

        return request(
            "mail",
            folder=folder,
            limit=limit,
            unread=False,
            query=query,
            after_id=after_id,
            page=page,
            offset=offset,
            full_text=full_text,
        )

    if "content" in cfg.get("grants", []):

        @tool
        def wait_for_verification_email(
            sender: str, after_id: str = "", timeout: int = 20, folder: str = "INBOX"
        ) -> dict[str, object]:
            """Report arrival from an exact sender without returning mail or codes. Sender is not proof of identity."""
            if not 1 <= timeout <= 45:
                raise Denied("Timeout must be 1 to 45 seconds.")
            expected = address(sender).casefold()
            deadline = time.monotonic() + timeout
            cursor = after_id
            while True:
                result = request(
                    "mail", folder=folder, limit=50, unread=False, after_id=cursor
                )
                if cursor:
                    for row in result["messages"]:
                        if row["From"].casefold() == expected:
                            return {"arrived": True, "cursor": row["message_id"]}
                cursor = result["cursor"]
                left = deadline - time.monotonic()
                if left <= 0:
                    return {"arrived": False, "cursor": cursor}
                if not result.get("more_new"):
                    time.sleep(min(2, left))

    if "calendar" in services:

        @tool
        def list_events(
            start: str,
            end: str,
            limit: int = 50,
            calendar: str = "default",
            offset: int = 0,
        ) -> dict[str, object]:
            """Selected calendar summaries. UTC YYYYMMDDTHHMMSSZ, up to 31 days. Not a free/busy check."""
            return request(
                "calendar",
                start=start,
                end=end,
                limit=limit,
                calendar=calendar,
                offset=offset,
            )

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
            """List a relative folder within Drive. Nested paths require the tree grant."""
            return request(
                "drive", folder=folder, query=query, offset=offset, limit=limit
            )

    def register_native(name, read):
        @wraps(getattr(native.Native(None), name))
        def proxy(**kwargs):
            return request(name, **kwargs)

        host.tool(name=prefix + name, annotations=READ if read else WRITE)(
            guarded(proxy)
        )

    for name, (_, read) in native.TOOLS.items():
        if enabled(cfg, name):
            register_native(name, read)

    def expose(fn):
        name = fn.__name__
        if not enabled(cfg, name):
            return fn
        annotations = (
            WRITE
            if TOOLS[name] in WRITES
            and name not in {"get_event", "search_events", "list_calendars"}
            else READ
        )
        return host.tool(name=prefix + name, annotations=annotations)(guarded(fn))

    @expose
    def list_folders() -> dict[str, object]:
        """List enabled system folders and message counts, including filtered senders."""
        return request("list_folders")

    @expose
    def read_attachment(
        message_id: str, number: int, folder: str = "INBOX"
    ) -> dict[str, object]:
        """Read bounded plain text, CSV or calendar data as untrusted UTF-8 text."""
        return request(
            "read_attachment", message_id=message_id, number=number, folder=folder
        )

    @expose
    def read_email(message_id: str, folder: str = "INBOX") -> dict[str, object]:
        """Read bounded plain text using a recent ProtonLite handle and source folder."""
        return request("read_email", message_id=message_id, folder=folder)

    @expose
    def download_attachment(
        message_id: str, number: int, folder: str = "INBOX"
    ) -> dict[str, object]:
        """Download one attachment as base64 by its one-based number. Never execute it."""
        return request(
            "download_attachment", message_id=message_id, number=number, folder=folder
        )

    @expose
    def organize_email(
        message_id: str, action: str, folder: str = "INBOX", destination: str = ""
    ) -> dict[str, object]:
        """Mark read/unread, flag/unflag, move to a folder or copy by adding a Labels/name label."""
        return request(
            "organize_email",
            message_id=message_id,
            action=action,
            folder=folder,
            destination=destination,
        )

    @expose
    def archive_email(message_id: str, folder: str = "INBOX") -> dict[str, object]:
        """Move a message to Archive."""
        return request("archive_email", message_id=message_id, folder=folder)

    @expose
    def delete_email(message_id: str, folder: str = "INBOX") -> dict[str, object]:
        """Move a message to Trash. Never permanently delete."""
        return request("delete_email", message_id=message_id, folder=folder)

    @expose
    def move_to_spam(message_id: str, folder: str = "INBOX") -> dict[str, object]:
        """Move a message to Spam."""
        return request("move_to_spam", message_id=message_id, folder=folder)

    @expose
    def save_draft(
        sender: str,
        recipients: list[str],
        subject: str,
        body: str,
        files: dict[str, str] | None = None,
        reply_id: str = "",
        forward_id: str = "",
        invitation: str = "",
        forward_as_message: bool = False,
        folder: str = "INBOX",
    ) -> dict[str, object]:
        """Save an unsent draft. Map Drive paths to reviewed SHA-256 digests. Forward as text or set forward_as_message for a reconstructed EML including approved attachments."""
        return request(
            "save_draft",
            sender=sender,
            recipients=recipients,
            subject=subject,
            body=body,
            files=files,
            reply_id=reply_id,
            forward_id=forward_id,
            invitation=invitation,
            forward_as_message=forward_as_message,
            folder=folder,
        )

    @expose
    def send_email(
        sender: str,
        recipients: list[str],
        subject: str,
        body: str,
        files: dict[str, str] | None = None,
        reply_id: str = "",
        forward_id: str = "",
        invitation: str = "",
        forward_as_message: bool = False,
        folder: str = "INBOX",
    ) -> dict[str, object]:
        """Send after user approval of exact recipients, content and files. Map paths to reviewed SHA-256 digests. Forward as text or set forward_as_message for a reconstructed EML including approved attachments."""
        return request(
            "send_email",
            sender=sender,
            recipients=recipients,
            subject=subject,
            body=body,
            files=files,
            reply_id=reply_id,
            forward_id=forward_id,
            invitation=invitation,
            forward_as_message=forward_as_message,
            folder=folder,
        )

    @expose
    def get_contact(contact_id: str) -> dict[str, object]:
        """Read a contact using its ProtonLite index handle."""
        return request("get_contact", contact_id=contact_id)

    @expose
    def create_contact(name: str, email: str) -> dict[str, object]:
        """Create a contact with one email address."""
        return request("create_contact", name=name, email=email)

    @expose
    def create_event(
        title: str,
        start: str,
        end: str,
        location: str = "",
        description: str = "",
        calendar: str = "default",
    ) -> dict[str, object]:
        """Create an event without attendees on the selected calendar. UTC YYYYMMDDTHHMMSSZ."""
        return request(
            "create_event",
            calendar=calendar,
            title=title,
            start=start,
            end=end,
            location=location,
            description=description,
        )

    @expose
    def download_file(path: str) -> dict[str, object]:
        """Download by relative path, returning base64 and SHA-256."""
        return request("download_file", path=path)

    @expose
    def upload_file(
        path: str,
        content: str | None = None,
        content_base64: str | None = None,
        etag: str = "",
    ) -> dict[str, object]:
        """Upload text or base64. With a reviewed file_id as etag, move the previous link into Versions before installing a new file."""
        return request(
            "upload_file",
            path=path,
            content=content,
            content_base64=content_base64,
            etag=etag,
        )

    @expose
    def create_folder(name: str) -> dict[str, object]:
        """Create a direct subfolder inside the selected folder."""
        return request("create_folder", name=name)

    @expose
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

    @expose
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

    @expose
    def delete_contact(contact_id: str, snapshot: str) -> dict[str, object]:
        """Permanently delete one reviewed contact. Get explicit user approval first."""
        return request("delete_contact", contact_id=contact_id, snapshot=snapshot)

    @expose
    def get_event(event_id: str) -> dict[str, object]:
        """Read a stored calendar record. A recurring handle identifies the series."""
        return request("get_event", event_id=event_id)

    @expose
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

    @expose
    def delete_event(event_id: str, snapshot: str) -> dict[str, object]:
        """Delete one reviewed non-recurring event without attendees. Get explicit approval first."""
        return request("delete_event", event_id=event_id, snapshot=snapshot)

    @expose
    def rename_file(path: str, file_id: str, new_name: str) -> dict[str, object]:
        """Rename a reviewed file inside the selected Drive folder using the handle from list_files."""
        return request("rename_file", path=path, file_id=file_id, new_name=new_name)

    @expose
    def trash_file(path: str, file_id: str) -> dict[str, object]:
        """Move one reviewed file to Drive Trash using the handle from list_files."""
        return request("trash_file", path=path, file_id=file_id)

    @expose
    def search_files(
        query: str, folder: str = "", max_folders: int = 10
    ) -> dict[str, object]:
        """Search file and directory names under the selected root. Check truncated."""
        return request(
            "search_files", query=query, folder=folder, max_folders=max_folders
        )

    @expose
    def copy_file(source: str, path: str, sha256: str) -> dict[str, object]:
        """Copy a reviewed Drive file to a new relative path. Use the digest from download_file."""
        return request("copy_file", source=source, path=path, sha256=sha256)

    @expose
    def list_calendars() -> dict[str, object]:
        """Check the owner-selected calendar and show its local alias."""
        return request("list_calendars")

    @expose
    def search_events(
        query: str, start: str, end: str, calendar: str = "default", offset: int = 0
    ) -> dict[str, object]:
        """Search 50 event titles per page in a UTC window of at most 31 days. Check more."""
        return request(
            "search_events",
            query=query,
            start=start,
            end=end,
            calendar=calendar,
            offset=offset,
        )

    @expose
    def find_duplicate_contacts() -> dict[str, object]:
        """Group contacts with identical email addresses. Verify identities before making changes."""
        return request("find_duplicate_contacts")
