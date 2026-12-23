"""Administrator bootstrap. Only the unprivileged enrolled bot runs DAV or MCP."""

import argparse
import contextlib
import fcntl
import hashlib
import http.client
import json
import os
import pwd
import re
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

BASE = Path("/opt/vultimail")
PYTHON = BASE / "dav-venv/bin/python"
CONFIG = Path("/etc/vultimail/dav.json")
RUNTIME = Path("/run/vultimail-dav")
SOCKET = RUNTIME / "gateway.sock"
TARGET = "unix:" + str(SOCKET)
UNIT = "vultimail-dav-managed.service"
CLI = "/usr/local/bin/vultimail-dav"
TS = "/usr/bin/tailscale"
SYSTEMD = Path("/run/systemd/system").is_dir()
LOCAL = ("127.0.0.1", 5232)


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def command(*args):
    subprocess.run(args, check=True)


def account(calendar=False):
    require(
        CONFIG.with_name("config.json").exists(),
        "Enroll ProtonLite with read-write Contacts first, then rerun DAV setup.",
    )
    cfg = json.loads(CONFIG.with_name("config.json").read_text())
    local = cfg.get("protonlite", {})
    require(
        cfg.get("backend") == "protonlite"
        and "contacts" in local.get("services", [])
        and {"contact_details", "contact_create", "contact_edit"}
        <= set(local.get("grants", [])),
        "The owner must enable read-write Contacts first. No grants were changed.",
    )
    if calendar:
        require(
            "calendar" in local.get("services", [])
            and {"event_create", "event_edit"} <= set(local.get("grants", [])),
            "The owner must enable read-write Calendar first. No grants were changed.",
        )
    return hashlib.sha256(local["token"].encode()).hexdigest()


def calendar_profiles(rows):
    profiles = {}
    for alias, color, name in rows:
        require(
            re.fullmatch(r"default|calendar-[1-9][0-9]*", alias)
            and alias not in profiles,
            "Use unique enrolled calendar aliases.",
        )
        require(
            re.fullmatch(r"[0-9a-fA-F]{6}", color),
            "Use a six-digit RGB color without #.",
        )
        require(
            name.isprintable()
            and name.strip() == name
            and 0 < len(name) <= 100
            and not name.startswith("-"),
            "Use a printable calendar name of up to 100 characters.",
        )
        profiles[alias] = [color.upper(), name]
    require("default" in profiles, "Include the default calendar profile.")
    return profiles


def profile_flags(cfg):
    return [
        part
        for alias, (color, name) in cfg.get("profiles", {}).items()
        for part in ("--calendar-profile", alias, color, name)
    ]


def services(cfg):
    if cfg.get("profiles"):
        return (
            "CardDAV + CalDAV ("
            + ", ".join(
                f"{alias} = {name} #{color}"
                for alias, (color, name) in cfg["profiles"].items()
            )
            + ")"
        )
    return (
        "CardDAV + CalDAV (default calendar)" if cfg.get("calendar") else "CardDAV only"
    )


def worker_flags(cfg):
    if cfg.get("calendar") and cfg.get("profiles"):
        return profile_flags(cfg)
    return ["--calendar", "default"] if cfg.get("calendar") else ["--contacts-only"]


def bot():
    user = pwd.getpwuid(int((BASE / "dav-bot").read_text()))
    require(user.pw_uid > 0, "Refusing root as DAV user.")
    return user


def worker(cfg, *args):
    user = bot()
    require(user.pw_uid == cfg["uid"], "Configured bot changed.")
    # Device grants never cross accounts, transport modes, or origins.
    # Calendar access is granted per credential. Keep the original state path
    # so adding CalDAV neither invalidates nor expands old device credentials.
    identity = {k: v for k, v in cfg.items() if k not in ("calendar", "profiles")}
    scope = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    state = Path(user.pw_dir) / ".local/state/vultimail-dav-managed" / scope
    return [
        str(PYTHON),
        "-I",
        "-B",
        str(BASE / "vultimail_dav.py"),
        "--state",
        str(state),
        *args,
    ], {
        "user": user.pw_uid,
        "group": user.pw_gid,
        "extra_groups": os.getgrouplist(user.pw_name, user.pw_gid),
        "env": {"HOME": user.pw_dir, "PATH": "/usr/local/bin:/usr/bin:/bin"},
        "cwd": "/",
        "umask": 0o077,
    }


def supervise(cfg):
    # Retain the listener across worker restarts. Root never handles HTTP or
    # loads bot-writable code, state or QR data.
    with (RUNTIME / "running").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        (RUNTIME / "pid").write_text(str(os.getpid()))
        with socket.socket(
            socket.AF_UNIX if cfg["funnel"] else socket.AF_INET
        ) as server:
            if cfg["funnel"]:
                SOCKET.unlink(missing_ok=True)
                server.bind(str(SOCKET))
            else:
                server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                server.bind(LOCAL)
            fd = server.fileno()
            args, opts = worker(cfg, *worker_flags(cfg), "--listen-fd", str(fd))
            # Never unwind subprocess internals from a signal handler.
            stopping = False

            def shutdown(*_):
                nonlocal stopping
                stopping = True

            signal.signal(signal.SIGTERM, shutdown)
            while (
                not stopping
                and CONFIG.exists()
                and json.loads(CONFIG.read_text()) == cfg
            ):
                require(
                    account(cfg.get("calendar", False)) == cfg["account"],
                    "Enrollment changed.",
                )
                with subprocess.Popen(args, pass_fds=(fd,), **opts) as process:
                    try:
                        check_at = time.monotonic() + 3
                        while not stopping and process.poll() is None:
                            time.sleep(0.2)
                            if time.monotonic() >= check_at:
                                check_at = time.monotonic() + 3
                                require(
                                    account(cfg.get("calendar", False))
                                    == cfg["account"],
                                    "Enrollment changed.",
                                )
                    finally:
                        if process.poll() is None:
                            process.terminate()
                            try:
                                process.wait(5)
                            except subprocess.TimeoutExpired:
                                process.kill()
                for _ in range(50):
                    if stopping:
                        return
                    time.sleep(0.2)


def running():
    with (RUNTIME / "running").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False


def daemon(*args):
    return subprocess.Popen(
        args,
        start_new_session=True,
        cwd="/",
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def start():
    if SYSTEMD:
        command("install", "-m", "0644", BASE / UNIT, "/etc/systemd/system/")
        command("systemctl", "daemon-reload")
        command("systemctl", "enable", "--now", UNIT)
    elif not running():
        daemon(CLI, "--run")
        print(
            "Standalone host: add sudo vultimail-dav --start to the host startup hook after VultiMail."
        )


def tailscale(interactive):
    if not Path(TS).exists():
        require(interactive, "Tailscale is missing.")
        command("/bin/bash", BASE / "install-tailscale.sh")
    help_text = subprocess.run(
        [TS, "funnel", "--help"], capture_output=True, check=False
    )
    require(
        b"unix:" in help_text.stdout + help_text.stderr,
        "Upgrade Tailscale to a release supporting Funnel Unix sockets.",
    )
    if SYSTEMD:
        command("systemctl", "enable", "--now", "tailscaled")
    elif not Path("/run/tailscale/tailscaled.sock").exists():
        daemon("/usr/sbin/tailscaled", "--tun=userspace-networking")
        for _ in range(50):
            if Path("/run/tailscale/tailscaled.sock").exists():
                break
            time.sleep(0.2)
    status = subprocess.run([TS, "status", "--json"], capture_output=True, check=False)
    if json.loads(status.stdout or b"{}").get("BackendState") != "Running":
        require(
            interactive and sys.stdout.isatty(),
            "Sign in privately using sudo tailscale up.",
        )
        command(TS, "up")
    data = json.loads(subprocess.check_output([TS, "status", "--json"]))
    host = data["Self"]["DNSName"].rstrip(".")
    require(
        data["BackendState"] == "Running"
        and re.fullmatch(r"[a-z0-9.-]+\.ts\.net", host),
        "Enable MagicDNS and HTTPS in Tailscale.",
    )
    return "https://" + host


def has_route(url):
    data = json.loads(subprocess.check_output([TS, "funnel", "status", "--json"])) or {}
    if not any(value for key, value in data.items() if key != "ETag"):
        return False
    host = urlsplit(url).hostname + ":443"
    handlers = data.get("Web", {}).get(host, {}).get("Handlers", {})
    require(
        set(handlers) == {"/"}
        and handlers["/"].get("Proxy") == TARGET
        and data.get("AllowFunnel", {}).get(host) is True
        and not data.get("Foreground"),
        "Existing Tailscale Serve/Funnel configuration. Refusing to overwrite it.",
    )
    return True


def probe(url=None, unix=False, path="/"):
    if url:
        conn = http.client.HTTPSConnection(urlsplit(url).netloc, timeout=5)
    else:
        conn = http.client.HTTPConnection(*LOCAL, timeout=2)
    with contextlib.closing(conn):
        if unix:
            conn.sock = socket.socket(socket.AF_UNIX)
            conn.sock.settimeout(2)
            conn.sock.connect(str(SOCKET))
        conn.request("GET", path)
        response = conn.getresponse()
        marker = response.getheader("X-VultiMail-DAV")
        if response.status != 401 or not marker:
            raise OSError("Unexpected DAV endpoint")
        return marker


def ready(cfg, remote, attempts=1):
    for attempt in range(attempts):
        try:
            if not running():
                raise OSError("Not running")
            marker = probe(unix=cfg["funnel"])
            if remote:
                for path in ("/", "/.well-known/carddav", "/.well-known/caldav"):
                    if probe(cfg["url"], path=path) != marker:
                        raise OSError("Wrong gateway")
            return marker
        except (OSError, http.client.HTTPException):
            if attempt + 1 < attempts:
                time.sleep(1)
    require(
        False,
        "HTTPS verification failed. Check DNS, certificate, proxy and discovery paths."
        if remote
        else "DAV unavailable. Check service grants, connector, and existing listeners.",
    )


def show_health(cfg):
    # Read bot-owned data only as the enrolled bot. Reject reports from a
    # previous worker, even if the stale file survived a service restart.
    marker = ready(cfg, False)
    require(re.fullmatch("[0-9a-f]{32}", marker), "Invalid local DAV worker.")
    argv, opts = worker(cfg, "--report-health", marker)
    subprocess.run(argv, check=True, timeout=15, **opts)


def connect(cfg):
    start()
    ready(cfg, False, 30)
    created = False
    try:
        if cfg["funnel"] and not has_route(cfg["url"]):
            print(
                f"Publishing authenticated DAV ({services(cfg)}) on the public internet.",
                flush=True,
            )
            created = True
            command(TS, "funnel", "--bg", "--https=443", TARGET)
            require(has_route(cfg["url"]), "Funnel route was not installed.")
        ready(cfg, True, 45)
    except BaseException:
        if created and has_route(cfg["url"]):
            command(TS, "funnel", "--https=443", "off")
        raise
    print(services(cfg), "ready at", cfg["url"])


def stop(cfg, *, keep_route=False):
    if SYSTEMD:
        command("systemctl", "disable", "--now", UNIT)
    elif running():
        pid = int((RUNTIME / "pid").read_text())
        require(
            pid > 1
            and b"/opt/vultimail/dav_setup.py"
            in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0"),
            "Cannot verify running DAV supervisor.",
        )
        os.kill(pid, signal.SIGTERM)
    for _ in range(150):
        if not running():
            if not keep_route and cfg["funnel"] and has_route(cfg["url"]):
                command(TS, "funnel", "--https=443", "off")
            return
        time.sleep(0.1)
    raise SystemExit("Supervisor is still stopping.")


def save_config(cfg):
    tmp = CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg))
    tmp.replace(CONFIG)


def switch_calendar(cfg, enable, profiles=None):
    """Restart the managed worker in place without changing the HTTPS route."""
    require(account(enable) == cfg["account"], "Enrollment changed.")
    require(bot().pw_uid == cfg["uid"], "Configured bot changed.")
    require(running(), "Start the existing gateway before changing its services.")
    if cfg["funnel"]:
        require(has_route(cfg["url"]), "Funnel is not active.")
    updated = dict(cfg)
    if enable:
        updated["calendar"] = True
        if profiles:
            updated["profiles"] = calendar_profiles(profiles)
    else:
        updated.pop("calendar", None)
        updated.pop("profiles", None)
    stop(cfg, keep_route=True)
    try:
        save_config(updated)
        start()
        ready(updated, True, 45)
    except BaseException:
        stop(updated, keep_route=True)
        save_config(cfg)
        start()
        ready(cfg, True, 45)
        print("Restored previous DAV configuration.", file=sys.stderr)
        raise
    print(services(updated), "ready at", updated["url"])


def pair_command(cfg, label, password, calendar):
    require(
        not calendar or cfg.get("calendar"), "Enable Calendar on the gateway first."
    )
    cmd = ["--pair", label, "--username", cfg["username"]]
    if not password:
        cmd.extend(["--url", cfg["url"]])
    if calendar:
        cmd.append("--grant-calendar")
        cmd.extend(profile_flags(cfg))
    return cmd


def dependencies():
    os.umask(0o022)
    try:
        command("/usr/bin/python3", "-I", "-m", "venv", BASE / "dav-venv")
        command(
            PYTHON,
            "-Im",
            "pip",
            "--isolated",
            "install",
            "--only-binary=:all:",
            "--require-hashes",
            "-r",
            BASE / "requirements-dav.txt",
        )
    finally:
        os.umask(0o077)


def setup(args, previous):
    require(args.funnel != args.private, "Choose --funnel or --private.")
    require(not args.funnel or not args.url, "Funnel chooses its own HTTPS origin.")

    username = args.username or (previous or {}).get("username", "vulti")
    require(re.fullmatch(r"[a-zA-Z0-9@._+-]{1,128}", username), "Invalid DAV username.")
    calendar = getattr(args, "with_calendar", False) or (previous or {}).get(
        "calendar", False
    )
    cfg = {
        "account": account(calendar),
        "uid": bot().pw_uid,
        "username": username,
        "funnel": args.funnel,
    }
    if calendar:
        cfg["calendar"] = True
        if previous and previous.get("profiles"):
            cfg["profiles"] = previous["profiles"]
    if args.private:
        url = args.url or (previous or {}).get("url") or input("Private HTTPS origin: ")
        require(
            re.fullmatch(r"https://[a-zA-Z0-9.-]+(:[0-9]{1,5})?/?", url)
            and urlsplit(url).port != 0,
            "Expected an HTTPS origin.",
        )
        cfg["url"] = url.rstrip("/")
    if previous:
        require(
            all(previous.get(k) == v for k, v in cfg.items()),
            "Different managed configuration. Use --stop before setting up again.",
        )
    dependencies()
    if args.funnel:
        cfg["url"] = tailscale(True)
        require(
            not previous or previous == cfg, "Tailscale hostname changed. Stop first."
        )
        has_route(cfg["url"])
    save_config(cfg)
    connect(cfg)
    return cfg


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    actions = parser.add_mutually_exclusive_group()
    for flag in ("setup", "start", "stop", "run", "status"):
        actions.add_argument("--" + flag, action="store_true")
    actions.add_argument(
        "--health", action="store_true",
        help="Show local DAV scan, conflict and write health for each collection",
    )
    actions.add_argument(
        "--enable-calendar",
        action="store_true",
        help="Add the enrolled default calendar to a running gateway",
    )
    actions.add_argument(
        "--disable-calendar", action="store_true", help="Return to CardDAV only"
    )
    actions.add_argument("--phone-regions", nargs="+", metavar="COUNTRY",
                         help="Normalize new local phone numbers for these regions, or off")
    actions.add_argument("--revoke")
    actions.add_argument(
        "--device-calendars",
        metavar="LABEL",
        help="Grant the currently served calendars to an existing paired device",
    )
    actions.add_argument(
        "--device-contacts-only",
        metavar="LABEL",
        help="Remove calendar access from an existing paired device",
    )
    parser.add_argument(
        "--calendar-profile",
        action="append",
        nargs=3,
        metavar=("ALIAS", "RRGGBB", "NAME"),
        help="Repeat with --enable-calendar for each enrolled calendar, including default",
    )
    parser.add_argument(
        "--with-calendar",
        action="store_true",
        help="Include the default calendar in setup or grant a new device all configured calendars",
    )
    parser.add_argument(
        "--password",
        action="store_true",
        help="Print a new device password once in a private terminal instead of QR",
    )
    parser.add_argument("--pair")
    parser.add_argument("--no-pair", action="store_true")
    parser.add_argument("--private", action="store_true")
    parser.add_argument("--funnel", action="store_true")
    parser.add_argument("--url")
    parser.add_argument("--username")
    args = parser.parse_args()
    device = (
        args.device_calendars
        if args.device_calendars is not None
        else args.device_contacts_only
    )
    if device is not None and (not device or args.pair is not None):
        parser.error("Choose one DAV operation and a device label")
    if args.calendar_profile and not args.enable_calendar:
        parser.error("--calendar-profile requires --enable-calendar")
    if args.password and not args.pair:
        parser.error("--password requires --pair LABEL")
    if args.with_calendar and not (args.pair or args.setup):
        parser.error("--with-calendar requires --pair or --setup")
    if not args.setup:
        if any((args.private, args.funnel, args.no_pair, args.url, args.username)):
            parser.error("Transport and user options require --setup")
        if bool(args.pair) == any(
            (
                args.start,
                args.stop,
                args.status,
                args.health,
                args.phone_regions,
                args.run,
                args.revoke,
                args.enable_calendar,
                args.disable_calendar,
                device,
            )
        ):
            parser.error("Choose one DAV operation")
    elif args.pair and args.no_pair:
        parser.error("Choose --pair or --no-pair")
    label = (
        device
        if device is not None
        else (args.pair if args.pair is not None else args.revoke)
    )
    if label is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", label):
        parser.error("Invalid device label")
    if args.pair or (args.setup and not args.no_pair):
        require(
            sys.stdout.isatty(),
            "Use a private terminal for pairing or specify --no-pair.",
        )
    require(os.geteuid() == 0, "Use sudo from a private administrator terminal.")
    os.umask(0o077)
    os.chdir("/")
    os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
    RUNTIME.mkdir(mode=0o700, exist_ok=True)
    cfg = json.loads(CONFIG.read_text()) if CONFIG.exists() else None
    if args.run:
        require(cfg, "Set up DAV first.")
        supervise(cfg)
        return
    with (RUNTIME / "setup").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.setup:
            cfg = setup(args, cfg)
            if args.no_pair:
                return
        else:
            require(cfg, "Run sudo vultimail-setup --dav first.")
            if args.enable_calendar or args.disable_calendar:
                switch_calendar(cfg, args.enable_calendar, args.calendar_profile)
                return
            if args.stop:
                stop(cfg)
                CONFIG.unlink()
                return
            if not args.revoke:
                require(
                    account(cfg.get("calendar", False)) == cfg["account"],
                    "Enrollment changed. Stop and reconfigure DAV.",
                )
            if args.start:
                if cfg["funnel"]:
                    require(
                        tailscale(False) == cfg["url"], "Tailscale hostname changed."
                    )
                connect(cfg)
                return
            if args.phone_regions:
                if args.phone_regions != ["off"]:
                    require(all(re.fullmatch("[a-zA-Z]{2}", c) for c in args.phone_regions),
                            "Choose two-letter country codes or off.")
                    if subprocess.run([PYTHON, "-I", "-c", "import phonenumbers"],
                                      stderr=subprocess.DEVNULL).returncode:
                        dependencies()
                argv, opts = worker(cfg, "--set-phone-regions", *args.phone_regions)
                subprocess.run(argv, check=True, **opts)
                return
            if args.health:
                show_health(cfg)
                return
            if args.status:
                if cfg["funnel"]:
                    require(has_route(cfg["url"]), "Funnel is not active.")
                ready(cfg, True)
                print(services(cfg), "ready at", cfg["url"])
                print("For local sync health run sudo vultimail-dav --health")
                return
        if device:
            if args.device_calendars:
                require(cfg.get("calendar"), "Enable Calendar first.")
                ready(cfg, True)
            flags = worker_flags(cfg) if args.device_calendars else ["--contacts-only"]
            cmd = [
                "--set-device-calendars",
                device,
                "--username",
                cfg["username"],
                *flags,
            ]
        elif args.revoke:
            cmd = ["--revoke", args.revoke]
        else:
            require(sys.stdout.isatty(), "Use a private terminal for pairing.")
            ready(cfg, True)
            cmd = pair_command(
                cfg, args.pair or "pixel", args.password, args.with_calendar
            )
            if args.password:
                print("Server", cfg["url"], "Username", cfg["username"], flush=True)
                print("Device password (shown once)", flush=True)
        argv, opts = worker(cfg, *cmd)
        subprocess.run(argv, check=True, **opts)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        sys.exit("DAV setup failed. Check the local installation and service status.")
