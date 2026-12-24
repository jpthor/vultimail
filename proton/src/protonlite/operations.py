"""Reviewed changes for the VultiMail client. No label-wide delete requests."""

from __future__ import annotations

from . import _blood

import base64
import re
import time
from urllib.parse import quote

from . import crypto
from .cardedit import Card, _head
from .errors import ProtonError


def identifier(value):
    if _blood.available():
        if isinstance(value, str):
            try:
                return _blood.call("operations.identifier", value=value)
            except ValueError:
                pass
        raise ProtonError("Invalid provider identifier.")
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_=-]{1,512}", value):
        raise ProtonError("Invalid provider identifier.")
    return value


def batch_success(payload, count):
    if _blood.available():
        if not _blood.call("operations.batch_success", payload=payload, count=count):
            raise ProtonError("Incomplete change. Inspect provider state before retrying.")
        return
    replies = payload.get("Responses")
    if replies is None and payload.get("Code") == 1000:
        return
    if (
        not replies
        or len(replies) != count
        or any((r.get("Response") or {}).get("Code") != 1000 for r in replies)
    ):
        raise ProtonError("Incomplete change. Inspect provider state before retrying.")


def invitation(raw, bundle, attendee):
    """Match the exact attendee in the stored card to its server-side record."""
    if raw.get("IsOrganizer") != 0 or raw.get("RecurrenceID") is not None:
        raise ProtonError("Expected a series master invitation.")
    organizers, matches = [], []
    uid = raw.get("UID")
    if not uid:
        raise ProtonError("Missing invitation UID.")
    for item in [*raw["SharedEvents"], *raw.get("AttendeesEvents", [])]:
        data = item["Data"]
        if item["Type"] in (1, 3):
            data = crypto.decrypt_attachment(
                base64.b64decode(raw["SharedKeyPacket"]),
                base64.b64decode(data),
                [bundle],
            ).decode("utf-8")
        elif item["Type"] not in (0, 2):
            raise ProtonError("Unknown invitation format.")
        card = Card(data, "VEVENT")
        if (
            card.values("UID") != [uid]
            or card.values("RECURRENCE-ID")
            or any(v.upper() == "CANCELLED" for v in card.values("STATUS"))
        ):
            raise ProtonError("Inactive or ambiguous invitation.")
        organizers.extend(card.values("ORGANIZER"))
        for index, key in card.keys.items():
            if key != "ATTENDEE":
                continue
            line = card.lines[index]
            head, _ = _head(line)
            if line[len(head) + 1 :].casefold() != "mailto:" + attendee.casefold():
                continue
            params = re.split(r';(?=(?:[^"]*"[^"]*")*[^"]*$)', head)
            tokens = [
                p.split("=", 1)[1].strip('"')
                for p in params
                if p.upper().startswith("X-PM-TOKEN=")
            ]
            if len(tokens) != 1 or not tokens[0]:
                raise ProtonError("Missing or ambiguous attendee token.")
            matches.append(tokens[0])
    if (
        len(organizers) != 1
        or not re.fullmatch(r"mailto:[^\s@]+@[^\s@]+", organizers[0], re.I)
        or len(matches) != 1
    ):
        raise ProtonError("Expected one organizer and one exact attendee.")
    info = raw.get("AttendeesInfo") or {}
    if info.get("MoreAttendees"):
        raise ProtonError("Incomplete attendee list.")
    rows = [
        r
        for r in info.get("Attendees", raw.get("Attendees", []))
        if r.get("Token") == matches[0]
    ]
    if len(rows) != 1:
        raise ProtonError("Expected one matching attendee record.")
    return rows[0]


class Operations:
    def cleanup_rows(self, label_id):
        from .client import MessageSummary

        if label_id not in ("3", "4"):
            raise ProtonError("Only Trash or Spam is eligible.")
        out = {}
        expected = None
        for page in range(1000):
            result = self.api.get(
                "/mail/v4/messages",
                params={
                    "LabelID": label_id,
                    "Page": page,
                    "PageSize": 100,
                    "Sort": "Time",
                    "Desc": 1,
                },
            )
            rows = result["Messages"]
            total = result["Total"]
            if (
                type(total) is not int
                or total < 0
                or (expected is not None and total != expected)
            ):
                raise ProtonError("Folder changed during review.")
            expected = total
            for raw in rows:
                ident = identifier(raw["ID"])
                if ident in out or label_id not in raw.get("LabelIDs", []):
                    raise ProtonError("Inconsistent folder contents.")
                out[ident] = MessageSummary.from_api(raw)
            if len(out) == total:
                return list(out.values())
            if not rows or len(out) > total:
                break
        raise ProtonError("Incomplete folder scan.")

    def delete_reviewed(self, label_id, ids):
        """Only delete a bounded, explicit batch in its reviewed source folder."""
        if (
            label_id not in ("3", "4")
            or not 1 <= len(ids) <= 100
            or len(set(ids)) != len(ids)
        ):
            raise ProtonError("Invalid cleanup batch.")
        result = self.api.put(
            "/mail/v4/messages/delete",
            json_body={"IDs": [identifier(i) for i in ids], "CurrentLabelID": label_id},
            accept_multiple=True,
        )
        batch_success(result, len(ids))

    def rsvp_event(self, calendar_id, event_id, attendee, response, expected_snapshot):
        from .client import _check_snapshot

        status = {"TENTATIVE": 1, "DECLINED": 2, "ACCEPTED": 3}.get(response.upper())
        if (
            not expected_snapshot
            or not status
            or not any(
                a["Email"].casefold() == attendee.casefold() and a.get("Status") == 1
                for a in self.addresses()
            )
        ):
            raise ProtonError("Invalid attendee or reply.")
        raw = self._raw_event(identifier(calendar_id), identifier(event_id))
        _check_snapshot(raw, event_id, expected_snapshot)
        bundle = self._calendar_keyring(calendar_id)
        current = invitation(raw, bundle, attendee)
        ident = identifier(current["ID"])
        if current["Status"] != status:
            if current.get("Comment"):
                raise ProtonError(
                    "Changing a commented reply requires preserving the original comment."
                )
            self.api.put(
                f"/calendar/v1/{calendar_id}/events/{event_id}/attendees/{ident}",
                json_body={
                    "Status": status,
                    "UpdateTime": int(time.time()),
                    "Comment": None,
                },
            )
            fresh = self._raw_event(calendar_id, event_id)
            verified = invitation(fresh, bundle, attendee)
            if (
                fresh.get("ID") != event_id
                or verified["ID"] != ident
                or verified["Status"] != status
            ):
                raise ProtonError("Response not confirmed. Inspect the event.")
        return response.upper()

    def busy_slots(self, address, start, end):
        if not 0 < end - start <= 31 * 86400:
            raise ProtonError("Unsupported time window.")
        slots = set()
        for kind in range(4):
            for page in range(50):
                result = self.api.get(
                    f"/calendar/v1/{quote(address, safe='')}/busy-schedule",
                    params={
                        "Start": start,
                        "End": end,
                        "Timezone": "UTC",
                        "Type": kind,
                        "Page": page,
                        "PageSize": 100,
                    },
                )
                data = result["BusySchedule"]
                if data["IsDataAccessible"] is not True or not isinstance(
                    data["BusyTimeSlots"], list
                ):
                    raise ProtonError("Availability unknown.")
                for item in data["BusyTimeSlots"]:
                    lo, hi = int(item["Start"]), int(item["End"])
                    if hi <= lo:
                        raise ProtonError("Invalid interval.")
                    if lo < end and hi > start:
                        slots.add((max(start, lo), min(end, hi)))
                if not data["More"]:
                    break
            else:
                raise ProtonError("Incomplete availability report.")
        return sorted(slots)

    def merge_contacts(self, target, source, target_snapshot, source_snapshot):
        plan = self.prepare_merge(target, source, target_snapshot, source_snapshot)
        if not plan["added"]:
            return False
        self.api.put(f"/contacts/v4/contacts/{target}", json_body={"Cards": plan["cards"]})
        return True

    def prepare_merge(self, target, source, target_snapshot, source_snapshot, *, preview=False):
        from .client import _check_snapshot
        from . import contacts

        if not target_snapshot or not source_snapshot or target == source:
            raise ProtonError("Review two different records.")
        keys = self._user_keys()

        def load(ident, snapshot):
            raw = self.api.get(f"/contacts/v4/contacts/{identifier(ident)}")["Contact"]
            _check_snapshot(raw, ident, snapshot)
            public, private = contacts.edit_cards(
                raw,
                keys,
                name=None,
                emails=None,
                phones=None,
                org=None,
                title=None,
                note=None,
            )
            main = Card(public, "VCARD")
            uid = main.values("UID")[0]
            private = private or f"BEGIN:VCARD\r\nVERSION:4.0\r\nUID:{uid}\r\nEND:VCARD"
            return main, Card(private, "VCARD")

        src = load(source, source_snapshot)
        dest = load(target, target_snapshot)
        if src[0].values("UID") == dest[0].values("UID"):
            raise ProtonError("Conflicting contact UIDs.")
        for i, (a, b) in enumerate(zip(dest, src)):
            if a.values("VERSION") != b.values("VERSION") or any(
                "group" in [v.casefold() for v in c.values("KIND")] for c in (a, b)
            ):
                raise ProtonError("Incompatible cards.")
            groups = {}
            seen = {
                (key, v.casefold())
                for key in ("EMAIL", "TEL", "ADR", "URL")
                for v in a.values(key)
            }
            for index, key in b.keys.items():
                if key not in {"EMAIL", "TEL", "ADR", "URL"}:
                    continue
                if i == 0 and key != "EMAIL":
                    raise ProtonError("Private field in the signed card.")
                line = b.lines[index]
                head, _ = _head(line)
                pair = (key, line[len(head) + 1 :].casefold())
                if pair in seen:
                    continue
                seen.add(pair)
                if "." in head.split(";", 1)[0]:
                    group, line = line.split(".", 1)
                    if group not in groups:
                        n = len(groups) + 1
                        while any(
                            l.lower().startswith(f"item{n}.") for l in a.lines + a.extra
                        ):
                            n += 1
                        groups[group] = f"item{n}"
                        for j, prop in b.keys.items():
                            if prop == "X-ABLABEL" and b.lines[j].startswith(
                                group + "."
                            ):
                                a.extra.append(
                                    groups[group] + "." + b.lines[j].split(".", 1)[1]
                                )
                    line = groups[group] + "." + line
                a.extra.append(line)
        added = [line for card in dest for line in card.extra]
        result = {"added": added, "target_name": dest[0].values("FN"),
                  "source_name": src[0].values("FN")}
        if preview or not added:
            return result
        private = dest[1].render() if dest[1].extra or len(dest[1].keys) > 2 else None
        cards = contacts.make_cards(dest[0].render(), private, keys[0])
        return {**result, "cards": cards}

    def contact_groups(self):
        from .client import _snapshot

        labels = self.api.get("/core/v4/labels", params={"Type": 2})["Labels"]
        groups = {
            identifier(r["ID"]): {"id": r["ID"], "name": r["Name"], "members": {}}
            for r in labels
        }
        index = {}
        for page in range(1000):
            payload = self.api.get(
                "/contacts/v4/contacts/emails", params={"PageSize": 100, "Page": page}
            )
            rows = payload["ContactEmails"]
            for r in rows:
                key = identifier(r["ID"])
                if key in index:
                    raise ProtonError("Contact index changed.")
                index[key] = r["Email"]
                for label in r["LabelIDs"]:
                    if label in groups:
                        groups[label]["members"][key] = r["Email"]
            if len(index) == payload["Total"]:
                break
            if not rows:
                raise ProtonError("Incomplete contact index.")
        else:
            raise ProtonError("Too many contacts.")
        for group in groups.values():
            group["snapshot"] = _snapshot(group)
        return groups, index

    def save_contact_group(self, group_id, name, emails, snapshot):
        groups, index = self.contact_groups()
        wanted = set()
        for email in emails:
            matches = [i for i, e in index.items() if e.casefold() == email.casefold()]
            if len(matches) != 1:
                raise ProtonError("Expected one indexed address per member.")
            wanted.add(matches[0])
        if any(
            g["id"] != group_id and g["name"].casefold() == name.casefold()
            for g in groups.values()
        ):
            raise ProtonError("Group name already taken.")
        if group_id:
            old = groups[identifier(group_id)]
            if snapshot != old["snapshot"]:
                raise ProtonError("Group changed.")
            previous = set(old["members"])
            if old["name"] != name:
                self.update_label(group_id, name=name)
        else:
            if snapshot:
                raise ProtonError("Missing existing group.")
            previous = set()
            label = self.api.post(
                "/core/v4/labels",
                json_body={"Name": name, "Type": 2, "Color": "#8080FF"},
            )["Label"]
            group_id = identifier(label["ID"])
        for verb, ids in (("label", wanted - previous), ("unlabel", previous - wanted)):
            values = sorted(ids)
            for n in range(0, len(values), 100):
                chunk = values[n : n + 100]
                reply = self.api.put(
                    f"/contacts/v4/contacts/emails/{verb}",
                    json_body={"LabelID": group_id, "ContactEmailIDs": chunk},
                    accept_multiple=True,
                )
                batch_success(reply, len(chunk))
        current = self.contact_groups()[0][group_id]
        if set(current["members"]) != wanted or current["name"] != name:
            raise ProtonError("Inspect partially updated group.")
        return current

    def export_vcards(self, rows):
        """Share lazy key unlocks only within one bounded export page."""
        from contextlib import ExitStack, nullcontext
        from .contacts import merged_vcard

        if not isinstance(rows, list) or len(rows) > 50:
            raise ValueError("Invalid export page.")
        with ExitStack() as stack:
            keys = {}

            def opener(bundle):
                if bundle not in keys:
                    keys[bundle] = stack.enter_context(crypto.unlocked(bundle))
                return nullcontext(keys[bundle])

            return [merged_vcard(row, self._user_keys, opener=opener) for row in rows]

    def read_vcard(self, key, *, for_edit=False):
        from .client import _snapshot
        from .contacts import edit_cards, merged_vcard

        raw = self.api.get(f"/contacts/v4/contacts/{identifier(key)}")["Contact"]
        if raw["ID"] != key:
            raise ProtonError("Different contact.")
        if for_edit:
            # Legacy layouts are readable but must never be rewritten implicitly.
            edit_cards(raw, self._user_keys(), name=None, emails=None, phones=None,
                       org=None, title=None, note=None)
        return merged_vcard(raw, self._user_keys), _snapshot(raw)

    def _vcard_parts(self, content, key="", snapshot=""):
        card = Card(content, "VCARD")
        (uid,) = card.values("UID")
        if (
            not uid
            or not card.values("FN")
            or card.values("VERSION") not in (["4.0"], ["3.0"])
        ):
            raise ProtonError("Expected vCard with UID, version and name.")
        if key:
            previous, tag = self.read_vcard(key, for_edit=True)
            if tag != snapshot or Card(previous, "VCARD").values("UID") != [uid]:
                raise ProtonError("Contact changed.")
        elif snapshot:
            raise ProtonError("Missing resource.")
        if len([l for l in card.lines if l]) != len(card.keys) + 2:
            raise ProtonError("Nested contact data is unsupported.")

        def part(lines):
            return "BEGIN:VCARD\r\n" + "\r\n".join(lines) + "\r\nEND:VCARD\r\n"

        public, private = [], []
        creating_v4 = not key and card.values("VERSION") == ["4.0"]
        if creating_v4:
            public.append("VERSION:4.0")
            private.append("VERSION:4.0")
            if not card.values("PRODID"):
                public.append("PRODID:-//protonlite//EN")
        for i, k in card.keys.items():
            line = card.lines[i]
            if k in ("UID", "VERSION"):
                if creating_v4:
                    continue
                public.append(line)
                private.append(line)
            elif k in ("PRODID", "FN", "EMAIL"):
                public.append(line)
            else:
                private.append(line)
        if creating_v4:
            public.append("UID:" + uid)
            private.append("UID:" + uid)
        return uid, part(public), part(private) if len(private) > 2 else None

    def save_vcard(self, content, key="", snapshot=""):
        from .contacts import make_cards

        _, public, private = self._vcard_parts(content, key, snapshot)
        cards = make_cards(public, private, self._user_keys()[0])
        if key:
            self.api.put(
                f"/contacts/v4/contacts/{identifier(key)}", json_body={"Cards": cards}
            )
            return key
        return self._post_contact(cards)

    def create_vcards(self, vcards):
        """Create a bounded batch, never overwriting or retrying a partial response."""
        from .contacts import make_cards

        if (not isinstance(vcards, list) or not 1 <= len(vcards) <= 100
                or any(not isinstance(v, str) for v in vcards)
                or sum(len(v.encode()) for v in vcards) > 2 * 1024 * 1024):
            raise ValueError("Invalid contact batch.")
        parts = [self._vcard_parts(v) for v in vcards]
        if len({uid for uid, _, _ in parts}) != len(parts):
            raise ValueError("Duplicate UID in contact batch.")
        bundle = self._user_keys()[0]
        # Close the signing context before HTTP, including any rate-limit wait.
        with crypto.unlocked(bundle) as signer:
            batch = [make_cards(public, private, bundle, signer=signer)
                     for _, public, private in parts]
        # Match WebClients' encryptAndSubmit.ts. The owner service serializes
        # calls. Only the bounded POSTs overlap, after all signing is complete.
        from concurrent.futures import ThreadPoolExecutor, wait as wait_for_posts
        from .errors import ContactCreateError

        chunks = [batch[i:i + 10] for i in range(0, len(batch), 10)]
        wait = getattr(self, "_next_contact_group", 0) - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._next_contact_group = time.monotonic() + len(chunks) / 9
        with ThreadPoolExecutor(max_workers=len(chunks)) as pool:
            # Join every in-flight write before returning, including on failure.
            jobs = [pool.submit(self._post_contacts, chunk, contact_import=True)
                    for chunk in chunks]
            wait_for_posts(jobs)
        # All submitted jobs have finished. Keep positive acknowledgements even
        # when a different request timed out. No failed request is replayed here.
        failures = [error for job in jobs if (error := job.exception()) is not None]
        if failures:
            from .errors import ContactBatchError

            def priority(error):
                # Never mask a permanent rejection with a concurrent timeout.
                if getattr(error, "status", None) == 429:
                    delay = getattr(error, "retry_after", None)
                    return (1, delay) if delay is not None else (2, 0)
                if type(error).__name__ in {"ReadTimeout", "ConnectTimeout", "ConnectionError"}:
                    return (0, 0)
                return (3, 0)

            cause = max(failures, key=priority)
            error = ContactBatchError(cause, len(jobs) - len(failures), len(jobs))
            # One-based positions only. The importer must never replay a chunk
            # acknowledged by Proton even if the next inventory is stale.
            error.unconfirmed = [i for i, job in enumerate(jobs, 1) if job.exception() is not None]
            raise error from None
        ids = [ident for job in jobs for ident in job.result()]
        if len(set(ids)) != len(ids):
            raise ContactCreateError()
        return ids

    def _post_contact(self, cards):
        return self._post_contacts([cards])[0]

    def _post_contacts(self, batch, *, contact_import=False):
        from .errors import ContactCreateError

        body = {"Contacts": [{"Cards": cards} for cards in batch], "Overwrite": 0, "Labels": 0}
        if contact_import:
            body["Import"] = 1
        result = self.api.post(
            "/contacts/v4/contacts",
            json_body=body,
            accept_multiple=True,
            **({"contact_import": True} if contact_import else {}),
        )
        # HTTP success can still contain a per-contact rejection. Never echo
        # Response.Error or the submitted card, even when the response is malformed.
        if not isinstance(result, dict):
            raise ContactCreateError()
        if result.get("Code") not in (None, 1000, 1001):
            raise ContactCreateError(result["Code"])
        rows = result.get("Responses")
        if not isinstance(rows, list) or len(rows) != len(batch):
            raise ContactCreateError()
        ids = [self._created_contact_id(row) for row in rows]
        if len(set(ids)) != len(ids):
            raise ContactCreateError()
        return ids

    @staticmethod
    def _created_contact_id(row):
        from .errors import ContactCreateError

        if not isinstance(row, dict):
            raise ContactCreateError()
        response = row.get("Response")
        if not isinstance(response, dict):
            raise ContactCreateError(row.get("Code"))
        if response.get("Code") not in (None, 1000) or response.get("Error"):
            raise ContactCreateError(response.get("Code"))
        contact = response.get("Contact")
        if not isinstance(contact, dict):
            raise ContactCreateError()
        try:
            return identifier(contact.get("ID"))
        except ProtonError:
            raise ContactCreateError() from None

    def read_ical(self, calendar_id, event_id):
        from .client import _snapshot
        from .calendar import editable_cards

        raw = self._raw_event(identifier(calendar_id), identifier(event_id))
        if raw["ID"] != event_id:
            raise ProtonError("Different event.")
        bundle = self._calendar_keyring(calendar_id)
        main, private = editable_cards(raw, bundle)
        extra = [private]
        for row in raw.get("AttendeesEvents", []):
            data = row["Data"]
            if row["Type"] in (1, 3):
                data = crypto.decrypt_attachment(
                    base64.b64decode(raw["SharedKeyPacket"]),
                    base64.b64decode(data),
                    [bundle],
                ).decode()
            extra.append(Card(data, "VEVENT"))
        for card in extra:
            if card.values("UID") != main.values("UID"):
                raise ProtonError("Event UID mismatch.")
            start = next(
                i for i, l in enumerate(card.lines) if l.upper() == "BEGIN:VEVENT"
            )
            main.extra.extend(
                card.lines[i]
                for i in range(start + 1, card.end)
                if card.keys.get(i) != "UID"
            )
        return main.render(), _snapshot(raw)

    def save_ical(self, calendar_id, content, key="", snapshot=""):
        from . import calendar

        parsed = Card(content, "VEVENT")
        (uid,) = parsed.values("UID")
        if not uid or not parsed.values("DTSTART") or not parsed.values("DTEND"):
            raise ProtonError("Expected a complete event.")
        if key:
            existing, tag = self.read_ical(calendar_id, key)
            old = Card(existing, "VEVENT")
            if snapshot != tag or old.values("UID") != [uid]:
                raise ProtonError("Event changed.")
            fields = {
                "SUMMARY": "summary",
                "LOCATION": "location",
                "DESCRIPTION": "description",
            }

            def other(card):
                return [
                    l
                    for i, l in enumerate(card.lines)
                    if l and card.keys.get(i) not in fields
                ]

            if other(old) != other(parsed):
                raise ProtonError(
                    "Use the typed event tools for time or attendee changes."
                )
            changes = {}
            for prop, argument in fields.items():
                values = parsed.values(prop)
                if len(values) > 1:
                    raise ProtonError("Ambiguous property.")
                if values != old.values(prop):
                    changes[argument] = calendar._unescape(values[0]) if values else ""
            if changes:
                self.update_event(
                    calendar_id, key, expected_snapshot=snapshot, **changes
                )
            return key
        if snapshot or parsed.values("ATTENDEE") or parsed.values("RECURRENCE-ID"):
            raise ProtonError("Use the invitation workflow for attendees.")
        starts = [parsed.lines[i] for i, k in parsed.keys.items() if k == "DTSTART"]
        ends = [parsed.lines[i] for i, k in parsed.keys.items() if k == "DTEND"]
        if len(starts) != 1 or len(ends) != 1:
            raise ProtonError("Invalid event time.")
        stack = []
        allowed = {(): {"VCALENDAR", "VEVENT"}, ("VCALENDAR",): {"VEVENT", "VTIMEZONE"},
                   ("VCALENDAR", "VTIMEZONE"): {"STANDARD", "DAYLIGHT"}}
        for line in filter(None, parsed.lines):
            head, prop = _head(line)
            if prop == "BEGIN":
                component = line[len(head) + 1:].upper()
                if component not in allowed.get(tuple(stack), set()):
                    raise ProtonError("Unsupported calendar component.")
                stack.append(component)
            elif prop == "END":
                stack.pop()
            elif prop == "METHOD":
                raise ProtonError("Use the invitation workflow.")
        start, end = (calendar.ical_to_datetime(line, strict=True) for line in (starts[0], ends[0]))
        rules = parsed.values("RRULE")
        if rules:
            if len(rules) != 1:
                raise ProtonError("Expected one recurrence rule.")
            calendar.validate_rule(rules[0], start)
        if end <= start:
            raise ProtonError("Invalid event range.")
        title = calendar._unescape((parsed.values("SUMMARY") or [""])[0])
        return self.create_event(
            calendar_id, summary=title, start=start, end=end, source_card=parsed
        )["id"]
