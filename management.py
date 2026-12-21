"""Optional operations over the same permission-scoped loopback DAV clients."""

import datetime
import hashlib
import re
import uuid
from collections import defaultdict
from xml.sax.saxutils import escape

from icalendar import Calendar

from suite import DAV, Denied, MAX, condition, relative


def checked(tag):
    if not tag:
        raise Denied("Read the current ETag first.")
    return condition(tag)


def register_management(services, tool, change, backend, record):
    if "calendar" in services:
        calendar_tools(services["calendar"], tool, change, backend, record)
    if "contacts" in services:
        contact_tools(services["contacts"], tool, change, backend, record)
    if "drive" in services:
        drive_tools(services["drive"], tool, change, backend)


def calendar_tools(config, tool, change, backend, record):
    @tool
    def list_calendars() -> dict[str, object]:
        """List owner-configured aliases. Pass calendar to event tools."""
        return {"calendars": ["default", *config.get("calendars", {})]}

    @tool
    def search_events(
        query: str, calendar: str = "default", offset: int = 0, limit: int = 50
    ) -> dict[str, object]:
        """Search event summaries using CalDAV calendar-query."""
        if not 1 <= len(query) <= 128:
            raise Denied("Supply a short search string.")
        report = (
            f"""<calendar-query xmlns="urn:ietf:params:xml:ns:caldav" xmlns:d="DAV:">
<d:prop><d:getetag/></d:prop><filter><comp-filter name="VCALENDAR"><comp-filter name="VEVENT">
<prop-filter name="SUMMARY"><text-match>{escape(query)}</text-match></prop-filter>
</comp-filter></comp-filter></filter></calendar-query>""".encode()
        )
        return backend("calendar", calendar).listing(
            report=report, offset=offset, limit=limit
        )

    @tool
    def check_availability(
        start: str, end: str, calendar: str = "default"
    ) -> dict[str, object]:
        """Request server-calculated VFREEBUSY for one calendar. UTC YYYYMMDDTHHMMSSZ.
        A failed or unsupported report means unknown availability."""
        for stamp in (start, end):
            if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", stamp):
                raise Denied("Invalid UTC time.")
            datetime.datetime.strptime(stamp, "%Y%m%dT%H%M%SZ")
        if end <= start:
            raise Denied("Invalid time range.")
        report = f"""<free-busy-query xmlns="urn:ietf:params:xml:ns:caldav">
<time-range start="{start}" end="{end}"/></free-busy-query>""".encode()
        raw, _ = backend("calendar", calendar).request(
            "REPORT",
            "",
            report,
            {"Depth": "1", "Content-Type": "application/xml"},
            True,
        )
        try:
            busy = Calendar.from_ical(raw).walk("VFREEBUSY")
        except ValueError:
            raise Denied("Invalid free/busy report. Availability is unknown.") from None
        if not busy or any(component.errors for component in busy):
            raise Denied("No usable free/busy report. Availability is unknown.")
        return {"calendar": calendar, "freebusy": raw.decode("utf-8-sig")}

    if config.get("write") is not True or not config.get("attendees"):
        return

    @change
    def rsvp_event(
        path: str, etag: str, attendee: str, response: str, calendar: str = "default"
    ) -> dict[str, object]:
        """Set an allowed attendee to accepted, declined or tentative. Applies to the
        series master. Server scheduling may notify the organizer. No separate email."""
        checked(etag)
        if (
            not isinstance(config["attendees"], list)
            or attendee not in config["attendees"]
            or response.upper()
            not in (
                "ACCEPTED",
                "DECLINED",
                "TENTATIVE",
            )
        ):
            raise Denied("Attendee or reply not allowed.")
        current = record("calendar", path, calendar=calendar)
        if current["etag"] != etag:
            raise Denied("Event changed. Read again.")
        data = Calendar.from_ical(current["content"])
        masters = [
            event for event in data.walk("VEVENT") if "RECURRENCE-ID" not in event
        ]
        if len(masters) != 1 or any(part.errors for part in data.walk()):
            raise Denied("Expected one valid event series.")
        event = masters[0]
        if "ORGANIZER" not in event or event.get("STATUS") == "CANCELLED":
            raise Denied("Expected an active invitation.")
        people = event.get("ATTENDEE", [])
        if not isinstance(people, list):
            people = [people]
        matches = [
            p for p in people if str(p).casefold() == "mailto:" + attendee.casefold()
        ]
        if len(matches) != 1:
            raise Denied("Expected one matching attendee.")
        matches[0].params["PARTSTAT"] = response.upper()
        matches[0].params["RSVP"] = "FALSE"
        return record("calendar", path, data.to_ical().decode(), etag, calendar)


def card_lines(card):
    lines = re.sub(r"\r?\n[ \t]", "", card.strip()).splitlines()
    if (
        not lines
        or lines[0] != "BEGIN:VCARD"
        or lines[-1] != "END:VCARD"
        or lines.count("END:VCARD") != 1
        or lines.count("BEGIN:VCARD") != 1
    ):
        raise Denied("Expected one vCard.")
    return lines


def values(lines, key):
    for line in lines:
        field, _, value = line.partition(":")
        if field.split(";")[0].upper() == key and value:
            yield value


def contact_tools(config, tool, change, backend, record):
    def cards(offset, limit):
        if not 1 <= limit <= 100:
            raise Denied("Scan 1 to 100 cards at a time.")
        page = backend("contacts").listing(offset=offset, limit=limit)
        size = 0
        rows = []
        for item in page["items"]:
            if item["collection"] or not item["path"].endswith(".vcf"):
                continue
            card = record("contacts", item["path"])
            size += len(card["content"].encode())
            if size > MAX:
                raise Denied("Use a smaller contact page.")
            rows.append((card["path"], card_lines(card["content"])))
        return rows, page["more"]

    @tool
    def find_duplicate_contacts(offset: int = 0, limit: int = 50) -> dict[str, object]:
        """Find exact email or normalized phone matches within one page. Review before merging."""
        rows, more = cards(offset, limit)
        index = defaultdict(set)
        for path, lines in rows:
            for address in values(lines, "EMAIL"):
                index["email", address.strip().casefold()].add(path)
            for phone in values(lines, "TEL"):
                digits = re.sub("[^0-9]", "", phone)
                if len(digits) >= 7:
                    index["phone", digits].add(path)
        return {
            "matches": [
                {"field": key[0], "paths": sorted(paths)}
                for key, paths in index.items()
                if len(paths) > 1
            ],
            "more": more,
        }

    @tool
    def list_contact_groups(offset: int = 0, limit: int = 50) -> dict[str, object]:
        """List vCard 4 groups and member URIs within one address book page."""
        rows, more = cards(offset, limit)
        return {
            "groups": [
                {"path": path, "members": list(values(lines, "MEMBER"))}
                for path, lines in rows
                if "group" in values(lines, "KIND")
            ],
            "more": more,
        }

    if config.get("write") is not True:
        return

    @change
    def save_contact_group(
        path: str, name: str, members: list[str], etag: str = ""
    ) -> dict[str, object]:
        """Create or replace a vCard 4 group with the supplied bare email addresses.
        Replacing rewrites group metadata. Requires adapter group support."""
        if (
            not re.fullmatch(r"[^\x00-\x1f\\;,]{1,60}", name)
            or len(members) > 500
            or any(
                not re.fullmatch(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9.-]+", m) for m in members
            )
        ):
            raise Denied("Invalid group name or member address.")
        uid = "urn:uuid:" + str(uuid.uuid4())
        if etag:
            current = record("contacts", path)
            lines = card_lines(current["content"])
            if current["etag"] != etag or "group" not in values(lines, "KIND"):
                raise Denied("Expected an unchanged group.")
            (uid,) = values(lines, "UID")
        lines = ["BEGIN:VCARD", "VERSION:4.0", "KIND:group", "UID:" + uid, "FN:" + name]
        lines.extend("MEMBER:mailto:" + email for email in dict.fromkeys(members))
        return record("contacts", path, "\r\n".join([*lines, "END:VCARD"]), etag)

    @change
    def merge_contacts(
        target: str, source: str, target_etag: str, source_etag: str
    ) -> dict[str, object]:
        """Add distinct EMAIL, TEL, ADR and URL fields to target. Keeps source for review.
        Delete the source separately only with approval."""
        checked(target_etag)
        checked(source_etag)
        a, b = record("contacts", target), record("contacts", source)
        if target == source or a["etag"] != target_etag or b["etag"] != source_etag:
            raise Denied("Read two distinct current contacts.")
        dest, src = card_lines(a["content"]), card_lines(b["content"])
        if list(values(src, "VERSION")) != list(values(dest, "VERSION")) or any(
            "group" in values(lines, "KIND") for lines in (src, dest)
        ):
            raise Denied("Use individual contacts with matching vCard versions.")
        seen = {line.casefold() for line in dest}
        for line in src:
            if (
                re.match(r"^(EMAIL|TEL|ADR|URL)[;:]", line, re.I)
                and line.casefold() not in seen
            ):
                dest.insert(-1, line)
                seen.add(line.casefold())
        return record("contacts", target, "\r\n".join(dest), target_etag)


def drive_tools(config, tool, change, backend):
    def drive():
        return backend("drive")

    def item(path, directory):
        relative(path)
        rows = drive().listing(path.rpartition("/")[0], exact=path)["items"]
        if len(rows) != 1 or rows[0]["collection"] != directory:
            raise Denied("Unexpected file or directory type.")
        return rows[0]

    @tool
    def search_files(
        query: str, folder: str = "", max_folders: int = 20
    ) -> dict[str, object]:
        """Search names recursively. Returns at most 100 results. Check truncated."""
        if not 1 <= len(query) <= 128 or not 1 <= max_folders <= 50:
            raise Denied("Use a short query and 1 to 50 folders.")
        queue = [folder]
        matches = []
        api = drive()
        truncated = False
        for index in range(max_folders):
            if not queue:
                break
            current = queue.pop(0)
            for row in api.listing(current, scan=True):
                if row["collection"]:
                    if len(queue) + index + 1 < max_folders:
                        queue.append(row["path"])
                    else:
                        truncated = True
                if query.casefold() in row["path"].split("/")[-1].casefold():
                    if len(matches) == 100:
                        return {"items": matches, "truncated": True}
                    matches.append(row)
        return {"items": matches, "truncated": truncated}

    versions = config.get("versions_folder")
    trash = config.get("trash_folder")
    shares = config.get("shares", {})

    def version_prefix(path):
        relative(path)
        return hashlib.sha256(path.encode()).hexdigest() + "-"

    if versions:

        @tool
        def list_file_versions(
            path: str, offset: int = 0, limit: int = 50
        ) -> dict[str, object]:
            """List VultiMail snapshots by original path. Excludes provider version history."""
            return drive().listing(
                versions, query=version_prefix(path), offset=offset, limit=limit
            )

    if trash:

        @tool
        def list_drive_trash(offset: int = 0, limit: int = 50) -> dict[str, object]:
            """List the configured recovery folder, separate from provider trash."""
            return drive().listing(trash, offset=offset, limit=limit)

    if shares:

        def destination(alias):
            if alias not in shares:
                raise Denied("Unknown sharing destination.")
            return DAV("share", shares[alias])

        @tool
        def list_share_destinations() -> dict[str, object]:
            """List owner-configured shared folders by alias. No credentials or URLs."""
            return {"destinations": list(shares)}

        @tool
        def list_shared_files(
            alias: str, offset: int = 0, limit: int = 50
        ) -> dict[str, object]:
            """List files at a configured sharing destination."""
            return destination(alias).listing(offset=offset, limit=limit)

    if config.get("write") is not True:
        return

    def transfer(method, path, target, etag, directory=False):
        checked(etag)
        api = drive()
        dest = api.origin + api.base + relative(target) + ("/" if directory else "")
        if target == path or target.startswith(path + "/"):
            raise Denied("Choose a different destination outside the source.")
        if item(path, directory)["etag"] != etag:
            raise Denied("Resource changed. Read its current ETag.")
        api.request(
            method,
            path,
            headers={"Destination": dest, "Overwrite": "F", **condition(etag)},
            collection=directory,
        )
        return {"path": target}

    @change
    def copy_file(path: str, destination: str, etag: str) -> dict[str, object]:
        """Copy a file within Drive without overwriting."""
        return transfer("COPY", path, destination, etag)

    @change
    def move_directory(path: str, destination: str, etag: str) -> dict[str, object]:
        """Move or rename an entire directory without overwriting. Requires folder ETag."""
        return transfer("MOVE", path, destination, etag, True)

    @change
    def copy_directory(path: str, destination: str, etag: str) -> dict[str, object]:
        """Copy an entire directory without overwriting. Requires folder ETag."""
        return transfer("COPY", path, destination, etag, True)

    if config.get("delete") is True and config.get("delete_directories") is True:

        @change
        def delete_directory(
            path: str, etag: str, confirm_path: str
        ) -> dict[str, object]:
            """Permanently delete a directory and ALL contents, including new arrivals.
            Require explicit owner approval of the whole tree. Repeat path to confirm.
            """
            checked(etag)
            if path != confirm_path or item(path, True)["etag"] != etag:
                raise Denied("Directory or confirmation changed.")
            drive().request("DELETE", path, headers=condition(etag), collection=True)
            return {"deleted_tree": path}

    if trash:

        @change
        def trash_drive_item(
            path: str, etag: str, directory: bool = False
        ) -> dict[str, object]:
            """Move a file or directory into the recovery folder. Remember its original path."""
            if path.startswith(trash + "/"):
                raise Denied("Already in the recovery folder.")
            target = trash + "/" + uuid.uuid4().hex + "-" + path.split("/")[-1]
            return transfer("MOVE", path, target, etag, directory)

        @change
        def restore_drive_item(
            path: str, destination: str, etag: str, directory: bool = False
        ) -> dict[str, object]:
            """Restore from the recovery folder to an unused destination."""
            if not path.startswith(trash + "/") or destination.startswith(trash + "/"):
                raise Denied("Choose a recovery item and an external destination.")
            return transfer("MOVE", path, destination, etag, directory)

    if versions:

        @change
        def snapshot_file(path: str, etag: str) -> dict[str, object]:
            """Save an explicit copy in the configured versions folder before edits."""
            stamp = datetime.datetime.now(datetime.timezone.utc).strftime(
                "%Y%m%dT%H%M%SZ"
            )
            target = (
                versions + "/" + version_prefix(path) + stamp + "-" + uuid.uuid4().hex
            )
            return transfer("COPY", path, target, etag)

        @change
        def restore_file_version(
            snapshot: str, destination: str, etag: str
        ) -> dict[str, object]:
            """Recover a saved version as a new file, preserving the snapshot."""
            if not snapshot.startswith(versions + "/"):
                raise Denied("Choose a version from the snapshots folder.")
            return transfer("COPY", snapshot, destination, etag)

    if shares:

        @change
        def share_file(
            path: str, alias: str, filename: str, etag: str
        ) -> dict[str, object]:
            """Publish a copy to an approved shared folder after explicit user approval.
            Anyone with access to that folder can read the copy. No public link is created.
            """
            if "/" in filename:
                raise Denied("Choose a single filename.")
            relative(filename)
            api = destination(alias)
            if item(path, False)["etag"] != etag:
                raise Denied("File changed.")
            data, tag = drive().request("GET", path, headers=checked(etag))
            if tag != etag:
                raise Denied("File changed.")
            return api.put(filename, data, "application/octet-stream")

        if config.get("delete") is True:

            @change
            def unshare_file(alias: str, filename: str, etag: str) -> dict[str, object]:
                """Delete the published copy from a dedicated share. Cannot recall downloads."""
                api = destination(alias)
                if "/" in filename or api.config.get("delete") is not True:
                    raise Denied("Share removal disabled or invalid filename.")
                if api.file_tag(filename) != etag:
                    raise Denied("Shared copy changed.")
                api.request("DELETE", filename, headers=checked(etag))
                return {"deleted": filename}
