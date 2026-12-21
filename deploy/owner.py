"""Interactive, owner-only Linux suite setup. No MCP tool can invoke this module."""
import getpass
import grp
import json
import os
from pathlib import Path
import pwd
import secrets
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from suite import DAV, relative

BASE = Path("/opt/vultimail")
STATE = Path.home() / ".config/vultimail"
CONFIG = Path("/etc/vultimail/config.json")
SERVICES = ("calendar", "contacts", "drive")
CAL = "http://127.0.0.1:8080/caldav/principal/calendars/"
BOOK = "http://127.0.0.1:8080/carddav/principal/contacts/default/"
DRIVE = "http://127.0.0.1:8686/"


def run(*args, **kwargs):
    subprocess.run(args, check=True, **kwargs)


def save(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        f.write(data)
    try:
        os.replace(f.name, path)
    finally:
        Path(f.name).unlink(missing_ok=True)


def merge(path, services):
    cfg = json.loads(path.read_text())
    if set(services) != set(SERVICES):
        raise ValueError()
    for name, entry in services.items():
        DAV(name, entry)
        if set(entry) != {"url", "username", "password", "write"} or entry["write"] is not False:
            raise ValueError()
    cfg.setdefault("dav", {}).update(services)
    save(path, json.dumps(cfg, indent=2) + "\n")


def start(restart=False):
    systemd = Path("/run/systemd/system").exists() and subprocess.run(
        ["systemctl", "--user", "show-environment"], stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL
    ).returncode == 0
    if systemd:
        run("systemctl", "--user", "daemon-reload")
    for name in ("carbonate", "drive"):
        unit = "vultimail-" + name
        if systemd:
            run("systemctl", "--user", "enable", unit + ".service")
            run("systemctl", "--user", "restart" if restart else "start", unit + ".service")
        else:
            tmux = ["tmux", "-L", "vultimail"]
            if subprocess.run([*tmux, "has-session", "-t", "=" + unit],
                              stderr=subprocess.DEVNULL).returncode == 0:
                if not restart:
                    continue
                run(*tmux, "kill-session", "-t", "=" + unit)
            run(*tmux, "new-session", "-d", "-s", unit,
                "/usr/local/bin/vultimail-adapters", name)
    if not systemd:
        print("Standalone mode. Run vultimail-setup --start after reboot.")


def discover(user, password, drive_password):
    shared = dict(username=user, password=password, write=False)
    api = DAV("calendar", dict(shared, url=CAL))
    calendars = []
    offset = 0
    while True:
        page = api.listing(offset=offset)
        calendars.extend(item for item in page["items"] if item["collection"])
        if not page["more"]:
            break
        offset += len(page["items"])
    if not calendars:
        raise ValueError()
    for i, item in enumerate(calendars, 1):
        print(i, ascii(item["name"]))
    choice = int(input("Calendar number to expose [1]: ") or "1")
    if not 1 <= choice <= len(calendars):
        raise ValueError()
    url = CAL + relative(calendars[choice - 1]["path"]) + "/"
    services = {
        "calendar": dict(shared, url=url),
        "contacts": dict(shared, url=BOOK),
        "drive": dict(username="local", password=drive_password, write=False, url=DRIVE),
    }
    for name, entry in services.items():
        print("Checking", name)
        DAV(name, entry).probe()
    return services


def owner_listener(port):
    # Never send the local secret to a different account squatting on this port.
    address = f"0100007F:{port:04X}"
    for line in Path("/proc/net/tcp").read_text().splitlines()[1:]:
        fields = line.split()
        if fields[1] == address and fields[3] == "0A":
            return int(fields[7]) == os.getuid()
    return False


def setup():
    run("sudo", "-v")
    if subprocess.run(["sudo", "test", "-f", str(CONFIG)]).returncode:
        run("sudo", "/usr/local/bin/vultimail-configure")
    print("This replaces Calendar, Contacts and Drive settings with read-only access.")
    print("Use a trusted host with ports 8080 and 8686 reserved for these adapters.")
    if input("Continue and restart both adapters? [y/N] ") != "y":
        return
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    STATE.chmod(0o700)
    print("First time? In a separate private owner terminal run /opt/vultimail/carbonate auth.")
    user = input("Carbonate full address: ").strip()
    password = getpass.getpass("Carbonate local bridge password (never your Proton password): ")
    if not user or not password:
        raise ValueError()
    remote = STATE / "rclone.conf"
    rc = [str(BASE / "rclone"), "--config", str(remote)]
    if not remote.exists() or input("Edit the existing rclone remote? [y/N] ") == "y":
        print("Create a Proton Drive remote named proton using the protondrive backend.")
        run(*rc, "config")
    remote.chmod(0o600)
    remotes = subprocess.check_output([*rc, "listremotes", "--long"], text=True)
    if not any(line.split()[:2] == ["proton:", "protondrive"] for line in remotes.splitlines()):
        raise SystemExit("Missing proton: remote with backend protondrive.")
    folder = input("Existing Drive folder to expose [Bot]: ").strip() or "Bot"
    relative(folder)
    print("Checking the selected Drive folder.")
    info = json.loads(subprocess.check_output([*rc, "lsjson", "--stat", "proton:" + folder]))
    if not info or info.get("IsDir") is not True:
        raise SystemExit("Select an existing Drive directory.")
    secret = secrets.token_urlsafe(32)
    hashed = subprocess.check_output(["htpasswd", "-niB", "local"], input=secret+"\n", text=True)
    save(STATE / "htpasswd", hashed)
    save(STATE / "folder", folder)
    save(STATE / "carbonate.secret", password)
    start(restart=True)
    print("Waiting for the local adapters.")
    for port in (8080, 8686):
        for _ in range(60):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=1):
                    if not owner_listener(port):
                        raise SystemExit(f"Unverified local listener on port {port}.")
                    break
            except OSError:
                time.sleep(1)
        else:
            raise SystemExit(f"Adapter unavailable on port {port}. Check the private owner session.")
    services = discover(user, password, secret)
    run("sudo", "-v")
    run("sudo", "-n", "/usr/local/bin/vultimail-setup", "--merge",
        input=json.dumps(services), text=True)
    print("Saved. Reconnect MCP clients and run vultimail-status as the bot.")


def main():
    os.umask(0o077)
    if os.geteuid() == 0 and sys.argv[1:] == ["--merge"]:
        merge(CONFIG, json.load(sys.stdin))
        return
    groups = os.getgrouplist(pwd.getpwuid(os.getuid()).pw_name, os.getgid())
    if os.geteuid() == 0 or grp.getgrnam("vultimail-clients").gr_gid in groups:
        raise SystemExit("Use the separate trusted owner account without sudo.")
    if sys.argv[1:] == ["--start"]:
        start()
    elif len(sys.argv) == 1 and all(os.isatty(fd) for fd in (0, 1, 2)):
        setup()
    else:
        raise SystemExit("Run vultimail-setup [--start] in a private terminal.")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Setup failed. Check local sessions and adapter settings before retrying.") from None
