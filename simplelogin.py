"""Owner-side SimpleLogin adapter and its local MCP client."""

import hmac
import json
import os
from pathlib import Path
import socket
import socketserver
import sys
from functools import wraps


sys.path.insert(0, str(Path(__file__).resolve().parent))
from suite import READ, WRITE, Denied, guarded

SOCKET = Path("/var/lib/vultimail-simplelogin/adapter.sock")
LIMIT = 1024 * 1024
TOOLS = {}


def operation(permission="read"):
    def register(fn):
        TOOLS[fn.__name__] = permission
        return fn

    return register


def allowed(cfg, name):
    permission = TOOLS[name]
    return permission == "read" or cfg.get(permission) is True


class AliasTools:
    @operation()
    def simplelogin_stats(self) -> dict[str, object]:
        """Get alias, forwarded, blocked and reply counts."""
        ...

    @operation()
    def list_aliases(self, query: str = "", page: int = 0) -> dict[str, object]:
        """List or search SimpleLogin aliases and counts, 20 per page starting at zero."""
        ...

    @operation()
    def alias_options(self) -> dict[str, object]:
        """Get custom alias suffixes and their signed_suffix values for create_custom_alias."""
        ...

    @operation()
    def list_forwarding_mailboxes(self) -> dict[str, object]:
        """List SimpleLogin forwarding destinations and verification status."""
        ...

    @operation()
    def list_reverse_aliases(self, alias_id: int, page: int = 0) -> dict[str, object]:
        """List contacts and reverse addresses for an alias. Pages start at zero."""
        ...

    @operation("write")
    def create_random_alias(self, note: str = "") -> dict[str, object]:
        """Create a random alias using SimpleLogin's default mailbox and settings."""
        ...

    @operation("write")
    def create_custom_alias(
        self, prefix: str, signed_suffix: str, mailbox_ids: list[int], note: str = ""
    ) -> dict[str, object]:
        """Create an alias with a signed suffix from alias_options. Without forwarding permission use only the verified default mailbox."""
        ...

    @operation("write")
    def set_alias_enabled(self, alias_id: int, enabled: bool) -> dict[str, object]:
        """Enable or disable an alias. Check current state before toggling once."""
        ...

    @operation("write")
    def create_reverse_alias(self, alias_id: int, contact: str) -> dict[str, object]:
        """Get or create a reverse address for one bare contact email. Sends no mail."""
        ...

    @operation("forwarding")
    def add_forwarding_mailbox(self, email: str) -> dict[str, object]:
        """Add a forwarding mailbox. SimpleLogin sends a verification email."""
        ...

    @operation("forwarding")
    def set_alias_mailboxes(
        self, alias_id: int, mailbox_ids: list[int]
    ) -> dict[str, object]:
        """Replace all forwarding destinations of one alias with verified mailbox IDs."""
        ...

    @operation("forwarding")
    def set_default_forwarding_mailbox(self, mailbox_id: int) -> dict[str, object]:
        """Make a verified mailbox the default destination for future aliases."""
        ...

    @operation("delete")
    def delete_alias(self, alias_id: int, confirm_email: str) -> dict[str, object]:
        """Delete one alias after explicit approval of its exact address and ID."""
        ...


def client(key):
    from protonlite_provider.simplelogin import API

    return API(key)


def dispatch(cfg, name, args):
    if not allowed(cfg, name):
        raise ValueError()
    api = client(cfg["key"])
    if name == "create_custom_alias" and cfg.get("forwarding") is not True:
        defaults = [
            m["id"]
            for m in api.list_forwarding_mailboxes()["mailboxes"]
            if m.get("default") is True
        ]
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
    raise Denied(
        "SimpleLogin unavailable or request rejected. Check state before retrying changes."
    )


def register_simplelogin(host, cfg):
    def register(name):
        @wraps(getattr(AliasTools(), name))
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
