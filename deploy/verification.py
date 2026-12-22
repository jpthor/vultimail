"""One live CAPTCHA, delivered only to the login owner's private terminal."""

import os
from pathlib import Path
import socket
import struct
import sys
import time
from urllib.parse import urlsplit


def check_url(url):
    if (
        not isinstance(url, str)
        or not 1 <= len(url) <= 8192
        or any(not 33 <= ord(c) <= 126 or c == "\\" for c in url)
    ):
        raise ValueError()
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or parts.netloc != "verify.proton.me"
        or parts.path not in ("", "/")
    ):
        raise ValueError()
    return url


def endpoint(state):
    info = state.lstat()
    if state.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError()
    return state / "verification.sock"


def same_owner(conn):
    if hasattr(socket, "SO_PEERCRED"):
        credentials = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        if struct.unpack("3i", credentials)[1] != os.getuid():
            raise PermissionError()


def prompt(challenge):
    # Enrollment runs in a private temporary directory under the locked owner state.
    path = endpoint(Path.cwd().parent)
    if "captcha" not in challenge.methods or not challenge.token:
        raise challenge
    url = check_url(challenge.web_url)
    timeout = 600
    if challenge.expires_at is not None:
        timeout = min(timeout, int(challenge.expires_at - time.time()))
    if timeout <= 0:
        raise TimeoutError("Proton verification expired.")
    deadline = time.monotonic() + timeout
    with socket.socket(socket.AF_UNIX) as listener:
        if path.is_socket():
            path.unlink()
        listener.bind(str(path))
        try:
            path.chmod(0o600)
            listener.listen(1)
            listener.settimeout(timeout)
            print("CAPTCHA", flush=True)
            with listener.accept()[0] as conn:
                same_owner(conn)
                conn.settimeout(max(0.01, deadline - time.monotonic()))
                conn.sendall(url.encode("ascii") + b"\n")
                if conn.recv(1) != b"Y" or time.monotonic() >= deadline:
                    raise PermissionError("Proton verification was not confirmed.")
                return challenge.token
        except TimeoutError:
            raise TimeoutError("Proton verification expired.") from None
        finally:
            path.unlink(missing_ok=True)


def confirm(state):
    if not all(os.isatty(fd) for fd in (0, 1, 2)):
        raise SystemExit("Use a private owner terminal for Proton verification.")
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(5)
        try:
            conn.connect(str(endpoint(state)))
        except (FileNotFoundError, ConnectionRefusedError):
            raise SystemExit("No Proton verification is waiting.") from None
        same_owner(conn)
        with conn.makefile("rb") as stream:
            line = stream.readline(8194)
        if not line.endswith(b"\n"):
            raise ValueError()
        url = check_url(line[:-1].decode("ascii"))
        print(
            "Complete this Proton CAPTCHA privately. Never share the link.",
            file=sys.stderr,
        )
        print(url, file=sys.stderr)
        if input("After completing the CAPTCHA, resume this enrollment? [y/N] ") != "y":
            raise SystemExit("Verification cancelled.")
        conn.sendall(b"Y")
        print("Confirmation sent. Check the original connection for the result.")
