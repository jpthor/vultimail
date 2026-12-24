"""Provider-side operation allowlist, independent of client discovery."""

import re
from . import management
from protonlite import _blood

LABELS = {
    "INBOX": "0",
    "Archive": "6",
    "Spam": "4",
    "Trash": "3",
    "Sent": "7",
    "Drafts": "8",
}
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


TOOLS.update({name: grant for name, (grant, _) in management.TOOLS.items()})


def address(value):
    if _blood.available():
        return _blood.call("provider.address", value=value)
    if not re.fullmatch(r"[a-zA-Z0-9._%+'-]{1,64}@[a-zA-Z0-9.-]{1,189}", value):
        raise ValueError()
    return value


def enabled(cfg, name):
    grant = TOOLS[name]
    service = GRANTS[grant][0]
    grants = cfg.get("grants", [])
    if _blood.available():
        return _blood.call(
            "provider.enabled", name=name, grant=grant, service=service,
            grants=list(grants), folders=list(cfg.get("folders", [])),
            services=list(cfg.get("services", [])),
        )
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
