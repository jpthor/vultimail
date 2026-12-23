"""Conservative phone parsing shared by contact review and DAV writes."""

import argparse
import hashlib
import re
from collections import defaultdict

import phonenumbers as phones


def require(condition):
    if not condition:
        raise ValueError("Incomplete contact")


def region(value):
    code = value.upper()
    if code not in phones.SUPPORTED_REGIONS:
        raise argparse.ArgumentTypeError("Use a supported two-letter country code")
    return code


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def propose(value, countries):
    """Require a valid national number and exact round trip, including the trunk prefix."""
    match = re.fullmatch(r"(?i)(tel:)?([+]?[0-9() .-]+)(;ext=[0-9]+)?", value)
    if not match:
        return None, "unsupported"
    prefix, raw, extension = match.groups()
    digits = re.sub("[^0-9]", "", raw)
    if not 7 <= len(digits) <= 15 or digits.startswith("00"):
        return None, "unresolved"
    if raw.startswith("+"):
        try:
            parsed = phones.parse(raw, None)
        except phones.NumberParseException:
            return None, "unsupported"
        if phones.is_valid_number(parsed):
            return phones.format_number(
                parsed, phones.PhoneNumberFormat.E164
            ), "international"
        return None, "unresolved"

    matches = {}
    for code in countries:
        try:
            parsed = phones.parse(digits, code)
        except phones.NumberParseException:
            continue
        national = phones.format_number(parsed, phones.PhoneNumberFormat.NATIONAL)
        if (
            phones.is_valid_number_for_region(parsed, code)
            and digits == re.sub("[^0-9]", "", national)
            and phones.number_type(parsed)
            in (
                phones.PhoneNumberType.MOBILE,
                phones.PhoneNumberType.FIXED_LINE,
                phones.PhoneNumberType.FIXED_LINE_OR_MOBILE,
            )
        ):
            number = phones.format_number(parsed, phones.PhoneNumberFormat.E164)
            matches[number] = code
    if len(matches) != 1:
        return None, "ambiguous" if matches else "unresolved"
    number, code = next(iter(matches.items()))
    return (prefix or "") + number + (extension or ""), code


def card_data(text, countries, *, unchanged=()):
    """Keep all original vCard bytes except the reviewed telephone values."""
    rows = re.split(r"(?<=\n)(?![ \t])", text)
    fields = defaultdict(list)
    for index, line in enumerate(rows):
        unfolded = re.sub(r"\r?\n[ \t]", "", line.rstrip("\r\n"))
        head, sep, value = unfolded.partition(":")
        if not sep:
            continue
        key = head.split(";", 1)[0].split(".")[-1].upper()
        fields[key].append((index, head, value))

    def values(key):
        return [v for _, _, v in fields[key]]

    require(values("BEGIN") == ["VCARD"] and values("END") == ["VCARD"])
    require(len(values("UID")) == 1 and values("UID")[0])
    uid = digest(values("UID")[0])
    name = next(iter(values("FN")), "(unnamed)")
    hints = set()
    for value in values("X-ABADR") + [s.rsplit(";", 1)[-1] for s in values("ADR")]:
        code = {
            "AUSTRALIA": "AU",
            "UNITED ARAB EMIRATES": "AE",
            "UAE": "AE",
            "DUBAI": "AE",
        }.get(value.strip().upper(), value.strip().upper())
        if code in phones.SUPPORTED_REGIONS:
            hints.add(code)
        elif code:
            hints.add("unknown")
    keys = {("email", v.strip().casefold()) for v in values("EMAIL") if "@" in v}
    changes = []
    issues = []
    for index, head, value in fields["TEL"]:
        if value in unchanged:
            continue
        if (
            '"' in head
            or "ENCODING=" in head.upper()
            or "\n" in rows[index].rstrip("\r\n")
        ):
            issues.append({"number": value, "reason": "unsupported"})
            continue
        new, reason = propose(value, set(countries) | (hints - {"unknown"}))
        if reason == "international":
            if ";ext=" not in value.lower():
                keys.add(("phone", new))
            continue
        if not new or reason not in countries or (hints and hints != {reason}):
            issues.append(
                {"number": value, "reason": "address conflict" if new else reason}
            )
            continue
        if ";ext=" not in new.lower():
            keys.add(("phone", re.sub("(?i)^tel:", "", new)))
        changes.append({"before": value, "after": new, "country": reason})
        rows[index] = head + ":" + new + rows[index][len(rows[index].rstrip("\r\n")) :]
    return {
        "uid": uid,
        "fingerprint": digest(text),
        "name": name,
        "keys": keys,
        "changes": changes,
        "issues": issues,
        "content": "".join(rows),
        "numbers": values("TEL"),
        "transferable": [v for k in ("EMAIL", "TEL", "ADR", "URL") for v in values(k)],
    }


def normalize_changes(text, previous, countries):
    old = set(card_data(previous, countries)["numbers"]) if previous else set()
    return card_data(text, countries, unchanged=old)["content"]
