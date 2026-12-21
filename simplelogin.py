"""Owner-side SimpleLogin adapter and its local MCP client."""
import hmac
import json
import os
from pathlib import Path
import re
import socket
import socketserver
import sys
from functools import wraps

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from suite import READ, WRITE, Denied, guarded

SOCKET = Path("/var/lib/vultimail-simplelogin/adapter.sock")
LIMIT = 1024 * 1024
STATS = ("nb_alias", "nb_forward", "nb_block", "nb_reply")
ALIAS = ("id", "email", "name", "enabled", "note", "mailboxes", *STATS[1:])
MAILBOX = ("id", "email", "verified", "default", "nb_alias")
CONTACT = ("id", "contact", "reverse_alias", "reverse_alias_address", "block_forward")
TOOLS = {}


def operation(permission="read"):
    def register(fn):
        TOOLS[fn.__name__] = permission
        return fn
    return register


def fields(row, keys):
    return {key: row[key] for key in keys if key in row}


def number(value, minimum=1):
    if type(value) is not int or not minimum <= value < 2**63:
        raise ValueError()
    return value


def address(value):
    if not re.fullmatch(r'[^\s@<>,;:"]{1,64}@[^\s@<>,;:"]{1,253}', value):
        raise ValueError()
    return value


def allowed(cfg, name):
    permission = TOOLS[name]
    return permission == "read" or cfg.get(permission) is True


class API:
    def __init__(self, key):
        self.key = key

    def request(self, method, path, body=None, **params):
        with httpx.Client(trust_env=False, follow_redirects=False, timeout=12) as client:
            with client.stream(method, "https://app.simplelogin.io/api/" + path,
                               headers={"Authentication": self.key}, params=params,
                               json=body) as response:
                response.raise_for_status()
                buf = bytearray()
                for chunk in response.iter_bytes(chunk_size=65536):
                    buf.extend(chunk)
                    if len(buf) > LIMIT:
                        raise ValueError()
                if self.key.encode() in buf:
                    raise ValueError()
                return json.loads(buf) if buf else {}

    @operation()
    def simplelogin_stats(self) -> dict[str, object]:
        """Get alias, forwarded, blocked and reply counts."""
        data = self.request("GET", "stats")
        return {key: number(data[key], 0) for key in STATS}

    @operation()
    def list_aliases(self, query: str = "", page: int = 0) -> dict[str, object]:
        """List or search SimpleLogin aliases and counts, 20 per page starting at zero."""
        rows = self.request("POST" if query else "GET", "v2/aliases",
                            {"query": query} if query else None, page_id=number(page, 0))
        return {"aliases": [fields(row, ALIAS) for row in rows["aliases"]]}

    @operation()
    def alias_options(self) -> dict[str, object]:
        """Get custom alias suffixes and their signed_suffix values for create_custom_alias."""
        data = self.request("GET", "v5/alias/options")
        return {"can_create": data["can_create"], "suffixes": [
            fields(row, ("suffix", "signed_suffix", "is_custom", "is_premium"))
            for row in data["suffixes"]]}

    @operation()
    def list_forwarding_mailboxes(self) -> dict[str, object]:
        """List SimpleLogin forwarding destinations and verification status."""
        rows = self.request("GET", "v2/mailboxes")["mailboxes"]
        return {"mailboxes": [fields(row, MAILBOX) for row in rows]}

    @operation()
    def list_reverse_aliases(self, alias_id: int, page: int = 0) -> dict[str, object]:
        """List contacts and reverse addresses for an alias. Pages start at zero."""
        data = self.request("GET", f"aliases/{number(alias_id)}/contacts", page_id=number(page, 0))
        return {"contacts": [fields(row, CONTACT) for row in data["contacts"]]}

    @operation("write")
    def create_random_alias(self, note: str = "") -> dict[str, object]:
        """Create a random alias using SimpleLogin's default mailbox and settings."""
        return fields(self.request("POST", "alias/random/new", {"note": note}), ALIAS)

    def verified(self, mailbox_ids):
        if not mailbox_ids or len(set(mailbox_ids)) != len(mailbox_ids):
            raise ValueError()
        valid = {row["id"] for row in self.list_forwarding_mailboxes()["mailboxes"]
                 if row.get("verified") is True}
        if any(number(i) not in valid for i in mailbox_ids):
            raise ValueError()
        return mailbox_ids

    @operation("write")
    def create_custom_alias(self, prefix: str, signed_suffix: str, mailbox_ids: list[int],
                            note: str = "") -> dict[str, object]:
        """Create an alias with a signed suffix from alias_options. Without forwarding permission use only the verified default mailbox."""
        if not prefix.strip() or not signed_suffix:
            raise ValueError()
        data = dict(alias_prefix=prefix, signed_suffix=signed_suffix,
                    mailbox_ids=self.verified(mailbox_ids), note=note)
        return fields(self.request("POST", "v3/alias/custom/new", data), ALIAS)

    @operation("write")
    def set_alias_enabled(self, alias_id: int, enabled: bool) -> dict[str, object]:
        """Enable or disable an alias. Check current state before toggling once."""
        path = f"aliases/{number(alias_id)}"
        current = self.request("GET", path)["enabled"]
        if type(enabled) is not bool or type(current) is not bool:
            raise ValueError()
        if current != enabled and self.request("POST", path + "/toggle")["enabled"] is not enabled:
            raise ValueError()
        return {"id": alias_id, "enabled": enabled}

    @operation("write")
    def create_reverse_alias(self, alias_id: int, contact: str) -> dict[str, object]:
        """Get or create a reverse address for one bare contact email. Sends no mail."""
        return fields(self.request("POST", f"aliases/{number(alias_id)}/contacts",
                                   {"contact": address(contact)}), (*CONTACT, "existed"))

    @operation("forwarding")
    def add_forwarding_mailbox(self, email: str) -> dict[str, object]:
        """Add a forwarding mailbox. SimpleLogin sends a verification email."""
        return fields(self.request("POST", "mailboxes", {"email": address(email)}), MAILBOX)

    @operation("forwarding")
    def set_alias_mailboxes(self, alias_id: int, mailbox_ids: list[int]) -> dict[str, object]:
        """Replace all forwarding destinations of one alias with verified mailbox IDs."""
        path = f"aliases/{number(alias_id)}"
        self.request("PATCH", path, {"mailbox_ids": self.verified(mailbox_ids)})
        return fields(self.request("GET", path), ALIAS)

    @operation("forwarding")
    def set_default_forwarding_mailbox(self, mailbox_id: int) -> dict[str, object]:
        """Make a verified mailbox the default destination for future aliases."""
        self.verified([mailbox_id])
        self.request("PUT", f"mailboxes/{number(mailbox_id)}", {"default": True})
        return {"id": mailbox_id, "default": True}

    @operation("delete")
    def delete_alias(self, alias_id: int, confirm_email: str) -> dict[str, object]:
        """Delete one alias after explicit approval of its exact address and ID."""
        path = f"aliases/{number(alias_id)}"
        if self.request("GET", path)["email"] != address(confirm_email):
            raise ValueError()
        if self.request("DELETE", path).get("deleted") is not True:
            raise ValueError()
        return {"id": alias_id, "deleted": True}


def dispatch(cfg, name, args):
    if not allowed(cfg, name):
        raise ValueError()
    api = API(cfg["key"])
    if name == "create_custom_alias" and cfg.get("forwarding") is not True:
        defaults = [m["id"] for m in api.list_forwarding_mailboxes()["mailboxes"]
                    if m.get("default") is True]
        if len(defaults) != 1 or args["mailbox_ids"] != defaults:
            raise ValueError()
    return getattr(api, name)(**args)


class Handler(socketserver.StreamRequestHandler):
    timeout = 5

    def handle(self):
        cfg = self.server.config
        try:
            line = self.rfile.readline(65537)
            if not line or len(line) > 65536:
                return
            message = json.loads(line)
            if not hmac.compare_digest(message["token"], cfg["token"]):
                return
            result = dispatch(cfg, message["name"], message["args"])
            data = json.dumps(result).encode()
            if len(data) > LIMIT or cfg["key"].encode() in data:
                raise ValueError()
        except Exception:
            data = b"null"
        self.wfile.write(data + b"\n")


def call(cfg, name, args):
    if not allowed(cfg, name):
        raise Denied("SimpleLogin operation disabled.")
    data = json.dumps(dict(token=cfg["token"], name=name, args=args)).encode()
    if len(data) >= 65536:
        raise Denied("SimpleLogin request too large.")
    try:
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(45)
            sock.connect(str(SOCKET))
            sock.sendall(data + b"\n")
            with sock.makefile("rb") as stream:
                result = json.loads(stream.readline(LIMIT + 1))
        if isinstance(result, dict):
            return result
    except (OSError, ValueError):
        pass
    raise Denied("SimpleLogin unavailable or request rejected. Check state before retrying changes.")


def register_simplelogin(host, cfg):
    def register(name):
        @wraps(getattr(API(None), name))
        def proxy(**kwargs):
            return call(cfg, name, kwargs)
        host.tool(annotations=READ if TOOLS[name] == "read" else WRITE)(guarded(proxy))

    for name in TOOLS:
        if allowed(cfg, name):
            register(name)


if __name__ == "__main__":
    config = json.loads(Path("simplelogin.json").read_text())
    SOCKET.unlink(missing_ok=True)
    with socketserver.UnixStreamServer(str(SOCKET), Handler) as server:
        server.config = config
        # DynamicUser workers authenticate using the per-installation local token.
        os.chmod(SOCKET, 0o666)
        server.serve_forever()
