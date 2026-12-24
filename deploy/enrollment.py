"""Single-use owner-approved credential enrollment. Optional bot-side sources use a private socket."""

import asyncio
import grp
import hashlib
import json
import logging
import os
from pathlib import Path
import pwd
import resource
import secrets
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lite
import owner
from suite import relative

SOCKET = lite.SOCKET.with_name("enroll.sock")
PROFILE = owner.STATE / "agent.json"
HELPER = owner.STATE / "credential-helper"
REQUEST = b"enroll\n"
MARKER = owner.BASE / "delegated-owner"
WINDOW = 900


def profile(path, *, aliases_only=False):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as f:
        info = os.fstat(f.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise PermissionError()
        if info.st_size > 16384:
            raise ValueError()
        cfg = json.load(f)
    return alias_profile(cfg) if aliases_only else validate_profile(cfg)


def alias_profile(cfg):
    """Bind a separate, explicitly approved operation with no Proton selectors."""
    import vulti_source

    if "access" in cfg:
        validate_profile(cfg)
        if "simplelogin" not in cfg or "vulti" not in cfg:
            raise ValueError()
        cfg = {
            "bot": cfg["bot"],
            "simplelogin": cfg["simplelogin"],
            "vulti": {k: cfg["vulti"][k] for k in ("command", "simplelogin")},
        }
    if (
        set(cfg) != {"bot", "simplelogin", "vulti"}
        or not isinstance(cfg["bot"], str)
        or not cfg["bot"]
    ):
        raise ValueError()
    validate_alias_permissions(cfg["simplelogin"])
    vulti_source.validate(cfg["vulti"], cfg, aliases_only=True)
    return dict(cfg, mode="attach-simplelogin")


def validate_alias_permissions(perms):
    if not isinstance(perms, list) or set(perms) - {"write", "delete", "forwarding"}:
        raise ValueError()


def validate_profile(cfg):
    required = {
        "bot",
        "username",
        "access",
        "calendars",
        "contacts",
        "drive",
        "senders",
        "totp",
    }
    if set(cfg) - {"simplelogin", "vulti"} != required or cfg["access"] not in (
        "metadata",
        "read-write",
    ):
        raise ValueError()
    for name in ("totp", "contacts"):
        if type(cfg[name]) is not bool:
            raise ValueError()
    for name in ("calendars", "senders"):
        values = cfg[name]
        if (
            not isinstance(values, list)
            or len(values) != len(set(values))
            or any(not isinstance(v, str) or not v.strip() for v in values)
        ):
            raise ValueError()
    if not isinstance(cfg["drive"], str):
        raise ValueError()
    if "*" in cfg["calendars"] and (
        cfg["calendars"] != ["*"] or cfg["access"] != "read-write"
    ):
        raise ValueError()
    if cfg["drive"] and cfg["drive"] != "/":
        relative(cfg["drive"])
    for address in cfg["senders"]:
        lite.address(address)
    if cfg["access"] == "metadata":
        if cfg["senders"] or "simplelogin" in cfg or len(cfg["calendars"]) > 1:
            raise ValueError()
    elif not cfg["senders"]:
        raise ValueError()
    if not isinstance(cfg["bot"], str) or not cfg["bot"]:
        raise ValueError()
    if not isinstance(cfg["username"], str) or not cfg["username"].strip():
        raise ValueError()
    if "simplelogin" in cfg:
        validate_alias_permissions(cfg["simplelogin"])
    if "vulti" in cfg:
        import vulti_source

        vulti_source.validate(cfg["vulti"], cfg)
    return cfg


def bot_uid(cfg):
    bot = pwd.getpwnam(cfg["bot"])
    if (
        bot.pw_uid in (0, os.getuid())
        or bot.pw_name == "vultimail"
        or (
            grp.getgrnam("vultimail-clients").gr_gid
            not in os.getgrouplist(bot.pw_name, bot.pw_gid)
        )
    ):
        raise PermissionError()
    return bot.pw_uid


def helper_identity():
    info = HELPER.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise PermissionError()
    return (info.st_dev, info.st_ino, info.st_ctime_ns)


def binding(cfg):
    return (
        hashlib.sha256(json.dumps(cfg, sort_keys=True, separators=(",", ":")).encode())
        .hexdigest()
        .encode()
    )


class RemoteSource:
    """Owner end of the UID-checked enrollment connection. No executable crosses it."""

    def __init__(self, conn):
        self.conn = conn

    async def read(self, kind):
        def receive():
            self.conn.settimeout(700)
            self.conn.sendall(kind.encode() + b"\n")
            with self.conn.makefile("rb") as stream:
                line = stream.readline(65537)
            if len(line) > 65536 or not line.endswith(b"\n"):
                raise ValueError()
            value = json.loads(line)
            if (
                not isinstance(value, str)
                or not 0 < len(value.encode()) <= 8192
                or any(c in value for c in "\x00\r\n")
            ):
                raise ValueError()
            return value

        return await asyncio.to_thread(receive)


async def credential(kind, expected):
    if isinstance(expected, RemoteSource):
        return await expected.read(kind)
    """One fixed selector in argv, one bounded secret on a private pipe."""
    if (
        kind not in {"proton-password", "proton-totp", "simplelogin-api-key"}
        or helper_identity() != expected
    ):
        raise PermissionError()
    proc = await asyncio.create_subprocess_exec(
        str(HELPER),
        kind,
        cwd=owner.STATE,
        stdin=subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        limit=8192,
        start_new_session=True,
    )
    try:
        line = await proc.stdout.readline()
        if await proc.stdout.read(1) or await proc.wait():
            raise ValueError()
        value = line.removesuffix(b"\n").removesuffix(b"\r").decode()
        if not value or any(c in value for c in "\x00\r\n"):
            raise ValueError()
        return value
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


class EnrollmentDiagnostic(Exception):
    """Only the enrollment adapter's sanitized traceback can cross the socket."""


async def authenticate(cfg, stage, helper, notify=None):
    password = await credential("proton-password", helper)
    proc = await asyncio.create_subprocess_exec(
        str(owner.BASE / "lite-venv/bin/python"),
        "-I",
        "-B",
        str(owner.BASE / "protonlite_service.py"),
        "--enroll",
        cwd=stage,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    errors = asyncio.create_task(proc.stderr.read())
    totp_requested = False
    try:
        proc.stdin.write(
            json.dumps(
                [cfg["username"], password, bool(cfg["calendars"]), cfg["totp"]]
            ).encode()
            + b"\n"
        )
        await proc.stdin.drain()
        challenges = 0
        while True:
            line = await proc.stdout.readline()
            if line == b"CAPTCHA\n":
                challenges += 1
                if challenges > 2:
                    raise PermissionError()
                if notify:
                    notify(b"captcha\n")
                continue
            if line != b"TOTP\n":
                break
            if totp_requested or not cfg["totp"]:
                raise PermissionError()
            totp_requested = True
            code = await credential("proton-totp", helper)
            if not code.isascii() or not code.isdecimal() or len(code) != 6:
                raise PermissionError()
            proc.stdin.write(json.dumps(code).encode() + b"\n")
            await proc.stdin.drain()
        proc.stdin.close()
        if not await proc.wait():
            return json.loads(line)
    except (BrokenPipeError, ConnectionResetError):
        # An import failure may happen before the first credential write.
        proc.stdin.close()
        await proc.wait()
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        report = (await errors).decode("utf-8", "replace")
    marker = "VultiMail enrollment diagnostic\n"
    if report.startswith(marker) and len(report) <= 6100:
        factor = "TOTP disabled in profile."
        if cfg["totp"]:
            factor = (
                "SDK requested TOTP." if totp_requested else "SDK did not request TOTP."
            )
        raise EnrollmentDiagnostic(f"{factor}\n{report.removeprefix(marker).rstrip()}")
    raise ValueError()


async def login(cfg, stage, helper, notify=None):
    details = await authenticate(cfg, stage, helper, notify)
    key = (
        await credential("simplelogin-api-key", helper)
        if "simplelogin" in cfg
        else None
    )
    return details, key


def scope(cfg, details, blocked):
    services = []
    policy = dict(
        user_id=details["user_id"],
        blocked_senders=blocked,
        simplelogin="simplelogin" in cfg,
    )
    if cfg["calendars"]:
        rows = details["calendars"]
        if cfg["calendars"] == ["*"]:
            ids = [row["id"] for row in rows]
        else:
            ids = []
            for name in cfg["calendars"]:
                (selected,) = [row["id"] for row in rows if row["name"] == name]
                ids.append(selected)
        if not ids or len(set(ids)) != len(ids) or not all(ids):
            raise ValueError()
        policy.update(
            calendar_id=ids[0],
            calendars={f"calendar-{i}": v for i, v in enumerate(ids[1:], 2)},
        )
        services.append("calendar")
    if cfg["contacts"]:
        services.append("contacts")
    if cfg["drive"]:
        services.append("drive")
        policy.update(drive_root=cfg["drive"], shares={})
    local = dict(uid=os.getuid(), token=secrets.token_hex(32), services=services)
    if cfg["access"] == "read-write":
        if not set(cfg["senders"]) <= set(details["senders"]):
            raise PermissionError()
        local.update(
            folders=list(lite.LABELS),
            senders=cfg["senders"],
            grants=[
                g
                for g, (service, _) in lite.GRANTS.items()
                if service in ["mail", *services] and g not in {"shares", "filters", "schedule", "calendar_admin"}
            ],
        )
    lite.validate(local)
    policy.update(local)
    return local, policy


def enrollment(cfg, fingerprint, blocked, helper, notify=None):
    """Stage first enrollment only. Never replace an existing session or alias key."""
    target = owner.STATE / lite.session_name(fingerprint)
    alias_file = owner.STATE / "simplelogin.json"
    if (
        (owner.STATE / "protonlite.json").exists()
        or target.exists()
        or ("simplelogin" in cfg and alias_file.exists())
    ):
        raise PermissionError()
    with tempfile.TemporaryDirectory(dir=owner.STATE) as temp:
        stage = Path(temp)
        owner.save(stage / "protonlite-recipient", fingerprint)
        try:
            details, key = asyncio.run(
                asyncio.wait_for(login(cfg, stage, helper, notify), 1500)
            )
        finally:
            # Also clean up after a killed verification subprocess.
            (owner.STATE / "verification.sock").unlink(missing_ok=True)
        local, policy = scope(cfg, details, blocked)
        candidate = stage / target.name
        owner.run(
            str(owner.BASE / "lite-venv/bin/python"),
            "-I",
            "-B",
            str(owner.BASE / "protonlite_service.py"),
            "--unlock",
            cwd=stage,
            timeout=65,
        )
        if (owner.STATE / "protonlite-recipient").read_text() != fingerprint:
            raise PermissionError()
        os.link(candidate, target)
        try:
            aliases = None
            if key:
                adapter = alias_adapter(cfg, key)
                aliases = owner.activate_aliases(adapter, attach=False)
            owner.activate_account(local, policy, blocked, aliases)
        except BaseException:
            target.unlink(missing_ok=True)
            if key:
                owner.stop_service("simplelogin")
                alias_file.unlink(missing_ok=True)
            raise


def alias_adapter(cfg, key):
    return dict(
        key=key,
        token=secrets.token_urlsafe(32),
        **{k: k in cfg["simplelogin"] for k in ("write", "forwarding", "delete")},
    )


def attachment_request(policy, aliases=None):
    local = {k: policy[k] for k in lite.LOCAL_KEYS if k in policy}
    owner.run(
        "sudo",
        "-n",
        "/usr/local/bin/vultimail-setup",
        "--save-simplelogin",
        input=json.dumps({"expected": local, "attach": aliases}),
        text=True,
    )


def attachment_policy():
    path = owner.STATE / "protonlite.json"
    if not path.is_file():
        raise SystemExit(
            "SimpleLogin attachment requires an enrolled ProtonLite account."
        )
    policy = json.loads(path.read_text())
    if policy.get("uid") != os.getuid() or not policy.get("grants"):
        raise SystemExit("SimpleLogin requires the configured read-write owner.")
    if policy.get("simplelogin") or os.path.lexists(owner.STATE / "simplelogin.json"):
        raise SystemExit(
            "SimpleLogin already configured. Use private setup to change it."
        )
    attachment_request(policy)
    return policy


def attach_simplelogin(cfg, approved, source):
    # Recheck the owner and active worker before asking Vulti for anything.
    policy = attachment_policy()
    if binding(policy).decode() != approved:
        raise PermissionError()
    key = asyncio.run(credential("simplelogin-api-key", source))
    path = owner.STATE / "protonlite.json"
    alias_path = owner.STATE / "simplelogin.json"
    previous = path.read_text()
    if json.loads(previous) != policy or os.path.lexists(alias_path):
        raise PermissionError()
    try:
        aliases = owner.activate_aliases(alias_adapter(cfg, key), attach=False)
        owner.save(path, json.dumps(dict(policy, simplelogin=True)))
        attachment_request(policy, aliases)
    except BaseException:
        try:
            if alias_path.exists():
                owner.stop_service("simplelogin")
        finally:
            alias_path.unlink(missing_ok=True)
            owner.save(path, previous)
        raise


def peer(conn):
    return struct.unpack(
        "3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
    )[1]


def serve(
    listener, cfg, fingerprint, blocked, uid, deadline, helper, inode, approved=None
):

    while time.monotonic() < deadline:
        listener.settimeout(max(0.01, deadline - time.monotonic()))
        with listener.accept()[0] as conn:
            if peer(conn) != uid:
                continue
            conn.settimeout(3)
            try:
                with conn.makefile("rb") as stream:
                    if helper is None:
                        if (
                            "vulti" not in cfg
                            or stream.readline(96) != b"source " + binding(cfg) + b"\n"
                        ):
                            continue
                    elif stream.readline(32) != REQUEST or stream.read(1):
                        continue
            except OSError:
                continue
            if (
                time.monotonic() >= deadline
                or bot_uid(cfg) != uid
                or not owner.delegated()
            ):
                return
            try:
                with owner.setup_lock():
                    attaching = cfg.get("mode") == "attach-simplelogin"
                    if SOCKET.stat().st_ino != inode or (
                        not attaching and profile(PROFILE) != cfg
                    ):
                        raise PermissionError()
                    SOCKET.unlink()
                    listener.close()
                    source = RemoteSource(conn) if helper is None else tuple(helper)
                    if attaching:
                        attach_simplelogin(cfg, approved, source)
                    else:
                        enrollment(cfg, fingerprint, blocked, source, conn.sendall)
            except EnrollmentDiagnostic as exc:
                conn.sendall(b"diagnostic " + json.dumps(str(exc)).encode() + b"\n")
                return
            except BaseException:
                conn.sendall(b"failed\n")
                return
            conn.sendall(b"connected\n")
            return


def disarm():
    if not owner.delegated():
        raise PermissionError()
    if SOCKET.is_socket() and SOCKET.lstat().st_uid == os.getuid():
        SOCKET.unlink()
    print("Pending enrollment disarmed. Active account grants are unchanged.")


def service_recipient():
    """Explicit opt-in for an unattended, owner-local key. Never alter an existing key."""
    marker = owner.STATE / "protonlite-recipient"
    if marker.exists():
        return marker.read_text()
    # Batch GnuPG may not create its home on a fresh service account.
    (Path.home() / ".gnupg").mkdir(mode=0o700, exist_ok=True)
    status = subprocess.check_output(
        [
            "gpg",
            "--no-options",
            "--batch",
            "--pinentry-mode",
            "loopback",
            "--passphrase",
            "",
            "--status-fd",
            "1",
            "--quick-generate-key",
            "VultiMail service " + secrets.token_hex(12),
            "rsa3072",
            "encrypt",
            "0",
        ],
        text=True,
        timeout=120,
    )
    for line in status.splitlines():
        if line.startswith("[GNUPG:] KEY_CREATED "):
            fingerprint = line.split()[-1]
            lite.session_name(fingerprint)
            owner.save(marker, fingerprint)
            return fingerprint
    raise ValueError()


def arm(*, headless=None):
    if not owner.delegated():
        raise SystemExit("Install with --owner before arming unattended enrollment.")
    owner.STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    if SOCKET.exists():
        raise SystemExit(
            "Disarm the previous request with vultimail-setup --disarm-agent first."
        )
    if headless:
        raw = sys.stdin.buffer.read(16385)
        if len(raw) > 16384:
            raise ValueError()
        if headless == "--simplelogin":
            cfg = alias_profile(json.loads(raw))
            uid = bot_uid(cfg)
            owner.prepare_socket(SOCKET.parent)
            approved = binding(attachment_policy()).decode()
            return listen(cfg, None, [], uid, None, approved=approved)
        cfg = validate_profile(json.loads(raw))
    else:
        cfg = profile(PROFILE)
    uid = bot_uid(cfg)
    owner.prepare_socket(SOCKET.parent)
    helper = None if "vulti" in cfg else helper_identity()
    blocked = json.loads(
        subprocess.check_output(
            ["sudo", "-n", "/usr/local/bin/vultimail-setup", "--policy"]
        )
    )
    if (owner.STATE / "protonlite.json").exists() or (
        "simplelogin" in cfg and (owner.STATE / "simplelogin.json").exists()
    ):
        raise SystemExit("Existing account. Use private vultimail-login.")
    if headless:
        if PROFILE.exists() and profile(PROFILE) != cfg:
            raise SystemExit(
                "A different owner profile exists. Review it privately first."
            )
        if headless == "--service-key":
            fingerprint = service_recipient()
        else:
            fingerprint = (owner.STATE / "protonlite-recipient").read_text()
    else:
        print(
            "Review the exact one-time enrollment. Read-write includes sending and permanent deletion."
        )
        print(
            "Credential source:",
            HELPER if helper else "Vulti MCP under the bot account",
        )
        print(
            "Access applies to ALL members of vultimail-clients. Read-write enables all mail folders."
        )
        print(json.dumps(cfg, indent=2, ensure_ascii=True))
        if (
            input(
                "Allow this bot to activate persistent access once within 15 minutes? [y/N] "
            )
            != "y"
        ):
            return
        fingerprint = owner.recipient()
    target = owner.STATE / lite.session_name(fingerprint)
    if (
        target.exists()
        or (owner.STATE / "protonlite.json").exists()
        or ("simplelogin" in cfg and (owner.STATE / "simplelogin.json").exists())
    ):
        raise SystemExit(
            "Existing access or saved session. Use private vultimail-login."
        )
    # Warm the owner's GPG agent privately before the unattended request.
    challenge = secrets.token_bytes(32)
    encrypted = subprocess.check_output(
        ["gpg", "--no-options", "--batch", "--recipient", fingerprint, "--encrypt"],
        input=challenge,
    )
    if (
        subprocess.check_output(
            [
                "gpg",
                "--no-options",
                "--batch",
                *(["--pinentry-mode", "error"] if headless else []),
                "--decrypt",
            ],
            input=encrypted,
        )
        != challenge
    ):
        raise PermissionError()
    owner.save(owner.STATE / "protonlite-recipient", fingerprint)
    if headless and not PROFILE.exists():
        owner.save(PROFILE, json.dumps(cfg))
    listen(cfg, fingerprint, blocked, uid, helper)


def listen(cfg, fingerprint, blocked, uid, helper, *, approved=None):
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(SOCKET))
        listener.listen(1)
        os.chmod(SOCKET, 0o666)
        data = [
            cfg,
            fingerprint,
            blocked,
            uid,
            time.monotonic() + WINDOW,
            helper,
            SOCKET.stat().st_ino,
            approved,
        ]
        child = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-B",
                str(Path(__file__).resolve()),
                "--listen",
                str(listener.fileno()),
            ],
            pass_fds=(listener.fileno(),),
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            cwd=owner.STATE,
        )
        child.stdin.write(json.dumps(data).encode())
        child.stdin.close()
    command = "vultimail-connect"
    if cfg.get("mode") == "attach-simplelogin":
        command += " --simplelogin"
    print(f"Armed for one request. The bot can run {command} now.")


def read_status(stream):
    line = stream.readline(65537)
    while line == b"captcha\n":
        print(
            "New Proton CAPTCHA required. Leave this running. The login owner must run "
            "vultimail-setup --verify privately within 10 minutes.",
            file=sys.stderr,
            flush=True,
        )
        line = stream.readline(65537)
    if line.startswith(b"diagnostic ") and len(line) <= 65536:
        print(json.loads(line[len(b"diagnostic ") :]), file=sys.stderr)
        return b"failed\n"
    return line


async def offer(conn, cfg):
    """Client owns its source selection. Never run a command received from a socket."""
    import vulti_source

    if pwd.getpwnam(cfg["bot"]).pw_uid != os.getuid():
        raise PermissionError()
    conn.sendall(b"source " + binding(cfg) + b"\n")
    conn.settimeout(1900)
    with conn.makefile("rb") as stream:
        request = await asyncio.to_thread(read_status, stream)
        selectors = (
            ["simplelogin-api-key"]
            if cfg.get("mode") == "attach-simplelogin"
            else ["proton-password", "proton-totp", "simplelogin-api-key"]
        )
        if request != selectors[0].encode() + b"\n":
            raise PermissionError()
        async with vulti_source.open_source(cfg["vulti"]) as get:
            for selector in selectors:
                if selector == "proton-totp" and not cfg["totp"]:
                    continue
                if selector == "simplelogin-api-key" and "simplelogin" not in cfg:
                    continue
                if request != selector.encode() + b"\n":
                    if selector == "proton-totp":
                        continue
                    raise PermissionError()
                secret = await get(selector)
                conn.sendall(json.dumps(secret).encode() + b"\n")
                request = await asyncio.to_thread(read_status, stream)
            if request != b"connected\n":
                raise PermissionError()


def trigger(*, aliases_only=False):
    if os.getuid() == 0:
        raise PermissionError()
    uid = int(MARKER.read_text())
    if uid in (0, os.getuid()):
        raise PermissionError()
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(3)
        conn.connect(str(SOCKET))
        if peer(conn) != uid:
            raise PermissionError()
        if aliases_only:
            alias_path = PROFILE.with_name("simplelogin-agent.json")
            cfg = profile(
                alias_path if os.path.lexists(alias_path) else PROFILE,
                aliases_only=True,
            )
        else:
            cfg = profile(PROFILE) if PROFILE.exists() else {}
        if "vulti" in cfg:
            try:
                asyncio.run(offer(conn, cfg))
            except Exception:
                raise SystemExit(
                    "Enrollment did not complete. Check profile matching and owner approval privately."
                ) from None
        else:
            conn.sendall(REQUEST)
            conn.shutdown(socket.SHUT_WR)
            conn.settimeout(1900)
            with conn.makefile("rb") as stream:
                if read_status(stream) != b"connected\n":
                    raise SystemExit(
                        "Enrollment did not complete. Stop and refer the owner to private setup."
                    )
    print("Connected. Run vultimail-status and discover tools through vultimail-mcp.")


if __name__ == "__main__":
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    logging.disable(logging.CRITICAL)
    try:
        if sys.argv[1:] in (["--trigger"], ["--trigger", "--simplelogin"]):
            trigger(aliases_only=len(sys.argv) == 3)
        elif len(sys.argv) == 3 and sys.argv[1] == "--listen":
            with socket.socket(fileno=int(sys.argv[2])) as listener:
                data = json.load(sys.stdin)
                inode = data[-2]
                try:
                    serve(listener, *data)
                finally:
                    if SOCKET.exists() and SOCKET.stat().st_ino == inode:
                        SOCKET.unlink()
        else:
            raise ValueError()
    except Exception:
        raise SystemExit(
            "No approved setup available. Stop and ask the owner to check enrollment."
        ) from None
