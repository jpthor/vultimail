"""Single-owner, serialized ProtonLite adapter. Only this process loads the session."""

import fcntl
import hmac
import json
import logging
import os
import signal
import socketserver
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lite
from protonlite_provider import provider
from protonlite_provider.provider import ProtonProvider

SESSION = Path("protonlite-session.json")
POLICY = Path("protonlite.json")


def session_path():
    from protonlite import __version__

    if __version__ != "0.4.0+jpthor.4":
        raise PermissionError()
    return Path(lite.session_name(Path("protonlite-recipient").read_text()))


def protect(fingerprint):
    provider.protect(SESSION, Path(lite.session_name(fingerprint)))


class Deadline(BaseException):
    """Interrupt SDK pagination even when it catches ordinary exceptions."""


def expired(signum, frame):
    raise Deadline()


class Handler(socketserver.StreamRequestHandler):
    timeout = 3

    def handle(self):
        try:
            line = self.rfile.readline(lite.REQUEST + 2)
            if not line.endswith(b"\n") or len(line) > lite.REQUEST + 1:
                return
            token, name, args = json.loads(line)
            reader = self.server.reader
            if not hmac.compare_digest(token, self.server.token):
                return
            if self.server.timed:
                signal.alarm(40)
            try:
                result = reader.dispatch(name, args)
            finally:
                if self.server.timed:
                    signal.alarm(0)
            encoded = json.dumps(result).encode()
            if len(encoded) >= lite.LIMIT:
                raise ValueError()
        except (Exception, Deadline):  # noqa: BLE001 - suppress provider details at IPC boundary
            encoded = b"null"
        self.wfile.write(encoded + b"\n")


class Server(socketserver.UnixStreamServer):
    timed = False

    def handle_error(self, request, client_address):
        pass  # Never log session, provider errors or private request data.


def main():
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    if os.geteuid() == 0 or Path.cwd().stat().st_mode & 0o077:
        raise PermissionError()
    if sys.argv[1:] == ["--unlock"]:
        # A read-only decrypt warms the GPG agent. Never refresh the session here.
        provider.open_client(session_path())
        return
    with open("protonlite.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if len(sys.argv) == 3 and sys.argv[1] == "--protect":
            protect(sys.argv[2])
            return
        if sys.argv[1:] in (["--calendars"], ["--identity"]):
            client = provider.open_client(session_path())
            print(
                json.dumps(
                    provider.identity(client, calendars=sys.argv[1] == "--calendars")
                )
            )
            return
        policy = json.loads(POLICY.read_text())
        token = policy.pop("token")
        account = ProtonProvider.from_session(session_path(), policy)
        lite.SOCKET.unlink(missing_ok=True)
        with Server(str(lite.SOCKET), Handler) as server:
            signal.signal(signal.SIGALRM, expired)
            server.timed = True
            server.token = token
            server.reader = account
            os.chmod(lite.SOCKET, 0o666)
            server.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001 - keep private startup errors out of logs
        raise SystemExit("ProtonLite unavailable. Check private owner setup.") from None
