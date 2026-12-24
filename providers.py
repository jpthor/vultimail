"""Shared tool catalog and policy enforcement for scoped account providers."""

from functools import wraps
import re
import time
from typing import Protocol

import native


class Provider(Protocol):
    """One configured account. Implementations own authentication and transport."""

    backend: str
    supported: frozenset[str]

    def dispatch(self, operation: str, args: dict) -> dict:
        """Return normalized data or raise on failure. Never retry on another account."""
        ...


SERVICES = ("calendar", "contacts", "drive")
GRANTS = {
    "schedule": ("mail", "schedule reviewed outbound messages"),
    "calendar_admin": ("calendar", "inspect and change sharing, invitations and preferences"),
    "filters": ("mail", "inspect and manage reviewed server-side mail rules"),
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
    "event_create": ("calendar", "create events (invitations also require send and confirmation)"),
    "download": ("drive", "download files directly inside the selected folder"),
    "contact_edit": ("contacts", "edit and delete contacts"),
    "event_edit": ("calendar", "read, edit and delete calendar records"),
    "file_edit": ("drive", "rename and trash files"),
    "upload": ("drive", "create files and folders directly inside the selected folder"),
}
WRITES = {
    "schedule",
    "calendar_admin",
    "filters",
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


def address(value):
    if not re.fullmatch(r"[a-zA-Z0-9._%+'-]{1,64}@[a-zA-Z0-9.-]{1,189}", value):
        raise ValueError()
    return value


def enabled(cfg, name):
    grant = TOOLS[name]
    service = GRANTS[grant][0]
    grants = cfg.get("grants", [])
    required = {
        "preview_filter_matches": {"content", "folders"},
        "backfill_filter": {"content", "organize", "folders"},
        "reply_all": {"content"},
        "schedule_email": {"send"},
        "merge_contact_batch": {"contact_details"},
        "list_contact_snapshots": {"contact_details"},
        "undo_contact_batch": {"contact_details"},
    }
    if not required.get(name, set()).issubset(grants):
        return False
    if name == "read_mail_thread" and "Sent" not in cfg.get("folders", []):
        return False
    if grant == "calendar_admin" and "event_edit" not in grants:
        return False
    if grant in ("tree_write", "shares") and not {
        "tree",
        "file_edit",
        "upload",
        "download",
    }.issubset(grants):
        return False
    if name == "create_contacts" and not {"contact_create", "contact_details"}.issubset(grants):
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


def mutates(name):
    if name in native.TOOLS:
        return not native.TOOLS[name][1]
    return TOOLS[name] in WRITES and name not in {
        "get_event",
        "search_events",
        "list_calendars",
    }


def permissions(cfg, operations=None):
    grants = cfg.get("grants", [])
    writable = (
        WRITES.intersection(grants)
        if operations is None
        else {TOOLS[name] for name in operations if name in TOOLS and mutates(name)}
    )
    return {
        "read_only": not writable,
        "folders": cfg.get("folders", ["INBOX"]),
        "mail_actions": [g for g in grants if GRANTS[g][0] == "mail"],
        "from_addresses": cfg.get("senders", []),
        "services": cfg["services"].copy(),
        "grants": grants,
        "service_permissions": {
            n: {
                "write": any(GRANTS[g][0] == n for g in writable),
                "delete": any(
                    GRANTS[g][0] == n
                    for g in writable & {"contact_edit", "event_edit", "file_edit"}
                ),
            }
            for n in cfg["services"]
        },
    }


CONTACT_ERRORS = (
    "ContactConflict", "ContactValidation", "ContactCreateError", "APIError", "ProtonError", "ValueError",
    "KeyError", "ReadTimeout", "ConnectTimeout", "ConnectionError",
    "Deadline", "SocketTimeout", "MissingReply",
)
BASE = frozenset({"mail", "probe", *SERVICES})
OPERATIONS = BASE.union(TOOLS)


def register(host, provider: Provider, scope: dict, *, aliases=None):
    """Intersect provider support and owner grants before exposing any tools."""
    from suite import READ, WRITE, Denied, guarded

    if "mail" not in provider.supported:
        raise ValueError("Mail support required.")
    services = list(scope["services"])
    grants = list(scope.get("grants", []))
    if not set(services) <= set(SERVICES) or not set(grants) <= GRANTS.keys():
        raise ValueError("Unknown service or grant.")
    if services and not {"probe", *services} <= provider.supported:
        raise ValueError("Provider does not support configured services.")
    supported_grants = {TOOLS[name] for name in provider.supported if name in TOOLS}
    # Structural grants enable recursion independently of management tools.
    if "drive" in services:
        supported_grants.add("tree")
    grants = [
        g
        for g in grants
        if g in supported_grants
        and (GRANTS[g][0] == "mail" or GRANTS[g][0] in services)
    ]
    cfg = dict(
        services=services,
        grants=grants,
        folders=list(scope.get("folders", ["INBOX"])),
        senders=list(scope.get("senders", [])),
    )
    allowed = {
        name for name in TOOLS if name in provider.supported and enabled(cfg, name)
    }
    allowed.update({"mail", *services})
    if services:
        allowed.add("probe")

    def tool(fn):
        return host.tool(name=fn.__name__, annotations=READ)(guarded(fn))

    def request(operation, **kwargs):
        try:
            if operation not in allowed or (
                operation == "probe" and kwargs.get("service") not in services
            ):
                raise PermissionError()
            if (
                operation == "mail"
                and kwargs.get("full_text")
                and "read_email" not in allowed
            ):
                raise PermissionError()
            if operation in ("reply_all", "schedule_email"):
                if kwargs.get("sender") not in cfg["senders"]:
                    raise PermissionError()
                if kwargs.get("send_at") and "schedule_email" not in allowed:
                    raise PermissionError()
            if (operation == "manage_calendar_share" and kwargs.get("action") == "invite"
                    and "send_email" not in allowed):
                raise PermissionError()
            identity = kwargs.pop("calendar_identity", "")
            if operation in {"create_event", "update_event", "save_event", "delete_event"}:
                if (kwargs.get("attendees") is not None or kwargs.get("remove_attendees") is not None
                        or kwargs.get("sender") or kwargs.get("confirmation")):
                    if (provider.backend != "protonlite" or "send_email" not in allowed
                            or kwargs.get("sender") not in cfg["senders"]
                            or (operation == "save_event" and not kwargs.get("path")
                                and "create_event" not in allowed)):
                        raise PermissionError()
                    kwargs = {"action": operation, "fields": kwargs}
                    operation = "calendar_invitation"
                else:
                    for key in ("attendees", "remove_attendees", "sender", "confirmation"):
                        kwargs.pop(key, None)
            # A private operation makes a version mismatch fail closed. Older
            # adapters may silently discard unfamiliar parameters.
            if identity:
                if provider.backend != "protonlite" or not re.fullmatch("[a-f0-9]{64}", identity):
                    raise PermissionError()
                kwargs = {"action": operation, "fields": kwargs, "identity": identity}
                operation = "bound_calendar"
            result = provider.dispatch(operation, kwargs)
            if operation == "probe" and result.get("ok") is not True:
                raise ValueError()
            if not isinstance(result, dict):
                raise ValueError()
        except Exception:  # Provider failures can contain private account data.
            raise Denied(
                "Provider unavailable or request outside scope. Stop and ask the owner. Verify state before retrying writes."
            ) from None

        delay = result.get("retry_after")
        timed = result.get("http") == 429 and type(delay) is int and 0 <= delay <= 300
        if operation in ("contacts", "read_contact", "check_contact_account") and "contact_error" in result:
            if timed:
                raise Denied(f"Contact read throttled (retry after {delay}s).")
            status = result.get("http")
            kind = result["contact_error"]
            if type(status) is int and 400 <= status <= 599:
                reason = f"http-{status}"
            elif kind in ("Deadline", "SocketTimeout", "ReadTimeout", "ConnectTimeout"):
                reason = "timeout"
            elif kind == "ConnectionError":
                reason = "connection"
            elif kind == "OversizedReply":
                reason = "oversized-reply"
            elif kind == "MissingReply":
                reason = "missing-reply"
            else:
                reason = "provider"
            raise Denied(f"Contact read failed ({reason}).")
        if operation in ("save_contact", "create_contacts") and "contact_error" in result:
            kind = result["contact_error"]
            if kind not in CONTACT_ERRORS:
                kind = "Unknown"
            detail = f"Contact write unconfirmed ({kind}"
            status, code = result.get("http"), result.get("code")
            if type(status) is int and 100 <= status <= 599:
                detail += f", HTTP {status}"
            if type(code) is int and 0 <= code <= 999999:
                detail += f", Proton code {code}"
            if timed:
                detail += f", retry after {delay}s"
            done, total = result.get("acknowledged"), result.get("total")
            if type(done) is int and type(total) is int and 0 <= done < total <= 10:
                detail += f", {done}/{total} requests acknowledged"
                positions = result.get("unconfirmed")
                if (isinstance(positions, list) and len(positions) == total - done
                        and all(type(i) is int and 1 <= i <= total for i in positions)):
                    detail += ", unconfirmed " + "/".join(map(str, positions))
            raise Denied(detail + "). Inspect before retrying.")
        return result

    if provider.backend == "protonlite" and "send_email" in allowed and cfg["senders"]:
        def family(operation, sender, **fields):
            if sender not in cfg["senders"]:
                raise Denied("Use an approved sender.")
            return provider.dispatch(operation, {"sender": sender, **fields})

        @host.tool(name="dav_invitation_info", annotations=WRITE)
        @guarded
        def dav_invitation_info(sender: str) -> dict[str, object]:
            """Preview the fixed family invitation and the public verification key."""
            return family("dav_invitation_info", sender)

        @host.tool(name="invite_dav_member", annotations=WRITE)
        @guarded
        def invite_dav_member(sender: str, address: str) -> dict[str, object]:
            """Send the fixed invitation after explicit approval of recipient and text."""
            return family("invite_dav_member", sender, address=address)

        @host.tool(name="verify_dav_reply", annotations=WRITE)
        @guarded
        def verify_dav_reply(sender: str, message_id: str) -> dict[str, object]:
            """Verify a direct reply from INBOX or the authorized Folders/bot and register without sending mail."""
            return family("verify_dav_reply", sender, message_id=message_id)

    sl = aliases
    if sl:
        import simplelogin

        simplelogin.register_simplelogin(
            host, sl if cfg.get("grants") else {"token": sl["token"]}
        )

    @tool
    def capabilities(check_services: bool = False) -> dict[str, object]:
        """Report provider permissions. Optional checks return no account data."""
        names = services + (["simplelogin"] if sl else [])
        result = dict(
            permissions(cfg, allowed),
            backend=provider.backend,
            services=names,
            operations=sorted(allowed),
        )
        if provider.backend == "protonlite" and "calendar" in services:
            result["service_permissions"]["calendar"]["invitation_actions"] = [
                action for action in ("create_event", "update_event", "save_event", "delete_event")
                if action in allowed and "send_email" in allowed and cfg["senders"]
            ]
        if sl:
            result["service_permissions"]["simplelogin"] = {
                k: bool(cfg.get("grants")) and sl.get(k) is True
                for k in ("write", "delete", "forwarding")
            }
            if any(result["service_permissions"]["simplelogin"].values()):
                result["read_only"] = False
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

    if "read_email" in allowed:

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
            calendar_identity: str = "",
        ) -> dict[str, object]:
            """Selected calendar summaries. UTC YYYYMMDDTHHMMSSZ, up to 31 days. Not a free/busy check."""
            return request(
                "calendar",
                calendar_identity=calendar_identity,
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

        if provider.backend == "protonlite" and "read_contact" in allowed:

            @tool
            def list_contact_records(
                page: int = 0, export: bool = False
            ) -> dict[str, object]:
                """List all contact handles in pages of 500, including phone-only records. Optional revision hints support incremental reads. Export pages of 50 include vCards but can repeat or omit records. Read the individual contact for edit snapshots."""
                return request("contacts", records=True, page=page, export=export)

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
        @wraps(getattr(native.Native(), name))
        def proxy(**kwargs):
            return request(name, **kwargs)

        host.tool(name=name, annotations=READ if read else WRITE)(
            guarded(proxy)
        )

    for name, (_, read) in native.TOOLS.items():
        if name in allowed:
            register_native(name, read)

    def expose(fn):
        name = fn.__name__
        if name not in allowed:
            return fn
        annotations = WRITE if mutates(name) else READ
        return host.tool(name=name, annotations=annotations)(guarded(fn))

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
        """Read bounded plain text using a recent message handle and source folder."""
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
        """Read a contact using its contact index handle."""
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
        timezone: str = "",
        rrule: str = "",
        attendees: list[str] | None = None,
        sender: str = "",
        confirmation: str = "",
        calendar_identity: str = "",
    ) -> dict[str, object]:
        """Use UTC YYYYMMDDTHHMMSSZ or local YYYYMMDDTHHMMSS with IANA timezone. Optional rrule for a simple series. To invite, supply sender and all attendees for a preview. Only after explicit owner approval repeat with confirmation. Timed meetings and supported series masters only."""
        return request(
            "create_event",
            calendar_identity=calendar_identity,
            attendees=attendees, sender=sender, confirmation=confirmation,
            calendar=calendar,
            timezone=timezone,
            rrule=rrule,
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
        attendees: list[str] | None = None,
        sender: str = "",
        confirmation: str = "",
        remove_attendees: list[str] | None = None,
        calendar_identity: str = "",
    ) -> dict[str, object]:
        """Edit a reviewed event. Supply remove_attendees explicitly for cancellations. Supply UTC start and end together. Series text edits affect all occurrences. To invite, supply sender and all attendees for a preview. Only after explicit owner approval repeat with confirmation. Timed meetings and supported series masters only."""
        return request(
            "update_event",
            remove_attendees=remove_attendees,
            calendar_identity=calendar_identity,
            attendees=attendees, sender=sender, confirmation=confirmation,
            event_id=event_id,
            snapshot=snapshot,
            title=title,
            start=start,
            end=end,
            location=location,
            description=description,
        )

    @expose
    def delete_event(
        event_id: str,
        snapshot: str,
        attendees: list[str] | None = None,
        sender: str = "",
        confirmation: str = "",
        calendar_identity: str = "",
    ) -> dict[str, object]:
        """Delete a reviewed event. For cancellation preview supply sender and all attendees. Repeat with confirmation only after explicit approval for deletion and notices."""
        return request(
            "delete_event", event_id=event_id, snapshot=snapshot,
            calendar_identity=calendar_identity,
            attendees=attendees, sender=sender, confirmation=confirmation,
        )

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
        """List selected aliases and opaque identities for binding calendar operations."""
        if provider.backend == "protonlite":
            return request("list_calendars", supports_pins=True)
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
