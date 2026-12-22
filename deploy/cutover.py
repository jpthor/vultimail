"""Retire pre-provider credentials once, without handing them to the new worker."""
import json
import os
from pathlib import Path


def retire(path):
    if not path.exists():
        return
    current = json.loads(path.read_text())
    if current.get("backend") == "protonlite":
        return
    if current.get("backend", "bridge") != "bridge" or not current.get("sha256"):
        raise SystemExit("Unknown active configuration. Archive it privately before installing.")
    backup = path.with_name("retired-config.json")
    blocked = path.with_name("blocked-senders.json")
    if backup.exists() or "INBOX" not in current.get("folders", []):
        raise SystemExit("Review the previous archive or restricted folder policy before installing.")
    filters = current.get("blocked_senders", [])
    if blocked.exists() and json.loads(blocked.read_text()) != filters:
        raise SystemExit("Review conflicting sender policies before installing.")
    if not blocked.exists():
        with blocked.open("x") as f:
            json.dump(filters, f)
    path.chmod(0o600)
    path.rename(backup)
    print("Previous credentials archived privately. Mail access requires native owner login.")


if __name__ == "__main__":
    os.umask(0o077)
    retire(Path("/etc/vultimail/config.json"))
