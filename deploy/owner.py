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
import lite
import simplelogin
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


def delegated():
    marker = BASE / "delegated-owner"
    return marker.is_file() and marker.read_text().strip() == str(os.getuid())


def authorize_setup():
    if not delegated():
        run("sudo", "-v")


def prepare_socket(directory):
    if delegated():
        if directory.is_symlink() or not directory.is_dir() or directory.stat().st_uid != os.getuid():
            raise SystemExit("Ask the administrator to check the delegated adapter directory.")
        return
    run("sudo", "install", "-d", "-m", "0711", "-o", str(os.getuid()), str(directory))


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
    if cfg.get("backend") in ("protonlite", "hybrid"):
        raise ValueError("Restore the previous configuration first.")
    cfg.setdefault("dav", {}).update(services)
    save(path, json.dumps(cfg, indent=2) + "\n")


def start(restart=False, names=("carbonate", "drive")):
    systemd = Path("/run/systemd/system").exists() and subprocess.run(
        ["systemctl", "--user", "show-environment"], stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL
    ).returncode == 0
    if systemd:
        run("systemctl", "--user", "daemon-reload")
    for name in names:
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


def configure_simplelogin(*, attach=True):
    path = STATE / "simplelogin.json"
    existing = json.loads(path.read_text()) if path.exists() else {}
    if existing and input("Reuse saved SimpleLogin authorization and permissions? [Y/n] ") != "n":
        adapter = existing
    else:
        key = getpass.getpass("SimpleLogin API key (never your account password): ").strip()
        if not key:
            raise ValueError()
        adapter = {
            "key": key, "token": secrets.token_urlsafe(32),
            "write": input("Allow creating aliases, changing enabled state and reverse aliases? [y/N] ") == "y",
            "forwarding": input("Allow changing forwarding destinations and defaults? [y/N] ") == "y",
            "delete": input("Allow permanent alias deletion? [y/N] ") == "y",
        }
    print("Checking SimpleLogin API access.")
    simplelogin.client(adapter["key"]).simplelogin_stats()
    prepare_socket(simplelogin.SOCKET.parent)
    save(path, json.dumps(adapter))
    start(restart=True, names=("simplelogin",))
    local = {k: adapter[k] for k in ("token", "write", "forwarding", "delete")}
    for _ in range(30):
        try:
            with socket.socket(socket.AF_UNIX) as probe:
                probe.settimeout(1)
                probe.connect(str(simplelogin.SOCKET))
            break
        except OSError:
            time.sleep(0.5)
    else:
        raise SystemExit("SimpleLogin adapter did not start.")
    simplelogin.call(local, "simplelogin_stats", {})
    if not attach:
        return local
    authorize_setup()
    run("sudo", "-n", "/usr/local/bin/vultimail-setup", "--save-simplelogin",
        input=json.dumps(local), text=True)


def validate_simplelogin(local):
    if (set(local) != {"token", "write", "forwarding", "delete"}
            or not isinstance(local["token"], str) or len(local["token"]) < 32
            or any(type(local[k]) is not bool for k in ("write", "forwarding", "delete"))):
        raise ValueError()


def save_simplelogin(path, local, uid=None):
    validate_simplelogin(local)
    cfg = json.loads(path.read_text())
    if cfg.get("backend") in ("protonlite", "hybrid"):
        if cfg["protonlite"]["uid"] != uid or not cfg["protonlite"].get("grants"):
            raise ValueError("Use the configured read-write owner.")
    cfg["simplelogin"] = local
    save(path, json.dumps(cfg, indent=2) + "\n")


def setup(only_simplelogin=False):
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    STATE.chmod(0o700)
    run("sudo", "-v")
    if subprocess.run(["sudo", "test", "-f", str(CONFIG)]).returncode:
        if input("Open the private Bridge CLI now? [Y/n] ") != "n":
            print("Sign in privately. After checking Bridge settings press Ctrl-B then D to continue.")
            run("tmux", "-L", "vultimail", "new-session", "-A", "-s", "bridge",
                "/usr/local/bin/vultimail-login", "--bridge")
            save(STATE / "managed-bridge", "tmux")
        run("sudo", "/usr/local/bin/vultimail-configure")
    if not only_simplelogin:
        if input("Set up or change Calendar, Contacts and Drive? [Y/n] ") != "n":
            setup_dav()
    if only_simplelogin or input("Connect SimpleLogin? [Y/n] ") != "n":
        configure_simplelogin()
    print("Reconnect MCP clients and run vultimail-status as the bot.")


def setup_dav():
    print("This replaces Calendar, Contacts and Drive settings with read-only access.")
    print("Use a trusted host with ports 8080 and 8686 reserved for these adapters.")
    if input("Continue and restart both adapters? [y/N] ") != "y":
        return
    saved = STATE / "carbonate.secret"
    email = STATE / "carbonate.user"
    if saved.exists() and email.exists() and input("Reuse Carbonate authorization? [Y/n] ") != "n":
        user, password = email.read_text(), saved.read_text()
    else:
        if input("Run Carbonate's private authorization now? [Y/n] ") != "n":
            run(str(BASE / "carbonate"), "auth")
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
    save(saved, password)
    save(email, user)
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
    print("Calendar, Contacts and Drive saved.")


def switch_config(action, *args):
    # Worker credentials are copied at connection time. Retire old sessions first.
    ctl = "/usr/local/bin/vultimail-ctl"
    run(ctl, "stop")
    try:
        action(*args)
    finally:
        if subprocess.run([ctl, "start"], check=False).returncode:
            print("Listener unavailable. Check sudo vultimail-ctl status before reconnecting.",
                  file=sys.stderr)


def previous_policy(path):
    current = json.loads(path.read_text()) if path.exists() else {}
    if current.get("backend") in ("protonlite", "hybrid"):
        raise SystemExit("ProtonLite already active. Restore the previous configuration before changing scope.")
    if current and "INBOX" not in current.get("folders", []):
        raise SystemExit("The existing configuration does not grant INBOX.")
    return current.get("blocked_senders", [])


def activate_lite(path, local, blocked, hybrid=False, aliases=None):
    lite.validate(local)
    if blocked != previous_policy(path):
        raise ValueError("Mail policy changed.")
    backup = path.with_name("before-protonlite.json")
    if backup.exists():
        raise SystemExit("A previous configuration is already saved. Check it before proceeding.")
    old = json.loads(path.read_text()) if path.exists() else None
    cfg = {"backend": "protonlite", "protonlite": local}
    if hybrid:
        if not old or not old.get("sha256"):
            raise SystemExit("Configure Bridge before selecting hybrid mode.")
        cfg = dict(old, backend="hybrid", protonlite=local)
    sl = (old or {}).get("simplelogin")
    # Do not hand a read-only worker a token that can authorize changes.
    if not hybrid and sl and local.get("grants"):
        cfg["simplelogin"] = sl
    elif not hybrid and sl and not any(sl.get(k) for k in ("write", "delete", "forwarding")):
        cfg["simplelogin"] = {"token": sl["token"]}
    if aliases is not None:
        if not local.get("grants") or sl:
            raise ValueError()
        validate_simplelogin(aliases)
        cfg["simplelogin"] = aliases
    save(backup, json.dumps(old))
    try:
        save(path, json.dumps(cfg, indent=2) + "\n")
    except Exception:
        backup.unlink()
        raise


def restore_lite(path, uid):
    current = json.loads(path.read_text())
    if current.get("backend") not in ("protonlite", "hybrid") or current["protonlite"]["uid"] != uid:
        raise SystemExit("No active ProtonLite configuration for this owner.")
    backup = path.with_name("before-protonlite.json")
    previous = json.loads(backup.read_text())
    if previous is None:
        path.unlink()
    else:
        save(path, json.dumps(previous, indent=2) + "\n")
    backup.unlink()


def stop_lite():
    if Path("/run/systemd/system").exists():
        subprocess.run(["systemctl", "--user", "disable", "--now", "vultimail-protonlite.service"],
                       check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["tmux", "-L", "vultimail", "kill-session", "-t", "=vultimail-protonlite"],
                   check=False, stderr=subprocess.DEVNULL)
    # A worker from an earlier connection must not keep using the old session.
    import fcntl
    with (STATE / "protonlite.lock").open("a") as lock:
        for _ in range(30):
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                time.sleep(0.2)
    raise SystemExit("Stop the ProtonLite owner service before continuing.")


def probe_lite(local):
    for _ in range(60):
        try:
            with socket.socket(socket.AF_UNIX) as sock:
                sock.settimeout(1)
                sock.connect(str(lite.SOCKET))
            break
        except OSError:
            time.sleep(0.25)
    else:
        raise SystemExit("ProtonLite service did not start.")
    lite.call(local, "mail", folder="INBOX", limit=1, unread=True)
    for service in local["services"]:
        print("Checking", service)
        lite.call(local, "probe", service=service)


def recipient():
    marker = STATE / "protonlite-recipient"
    if marker.exists():
        return marker.read_text()
    value = input("GPG encryption key fingerprint (Enter creates a private VultiMail key): ").strip()
    if value:
        return value.replace(" ", "")
    print("Choose a passphrase privately in GnuPG. The owner keyring protects the saved session.")
    identity = "VultiMail session " + secrets.token_hex(8)
    status = subprocess.check_output(
        ["gpg", "--status-fd", "1", "--quick-generate-key", identity, "rsa3072", "encrypt", "0"],
        text=True,
    )
    for line in status.splitlines():
        if line.startswith("[GNUPG:] KEY_CREATED "):
            fingerprint = line.split()[-1]
            lite.session_name(fingerprint)
            save(marker, fingerprint)
            return fingerprint
    raise SystemExit("GnuPG did not return an encryption key fingerprint.")


def reconnect(policy, local):
    """Stage a replacement sign-in without changing permissions or the active account."""
    if not policy.get("user_id"):
        raise SystemExit("Restore this older configuration with vultimail-setup --restore, then run vultimail-login.")
    python = str(BASE / "lite-venv/bin/python")
    marker = "protonlite-recipient"
    fingerprint = (STATE / marker).read_text()
    session = STATE / lite.session_name(fingerprint)
    with tempfile.TemporaryDirectory(dir=STATE) as tmp:
        stage = Path(tmp)
        save(stage / marker, fingerprint)
        candidate = stage / session.name
        run(python, "-I", "-B", "-m", "protonlite", "--session", str(candidate), "login")
        details = json.loads(subprocess.check_output(
            [python, "-I", "-B", str(BASE / "protonlite_service.py"), "--identity"], cwd=stage))
        if details["user_id"] != policy["user_id"]:
            raise SystemExit("Different Proton account. The original connection is unchanged.")
        if not set(local.get("senders", [])).issubset(details["senders"]):
            raise SystemExit("The approved sender list changed. Review the current configuration.")
        stop_lite()
        old = stage / "previous.gpg"
        try:
            if session.exists():
                os.link(session, old)
            os.replace(candidate, session)
            start(restart=True, names=("protonlite",))
            probe_lite(local)
        except BaseException:
            stop_lite()
            if old.exists():
                os.replace(old, session)
                start(restart=True, names=("protonlite",))
            else:
                session.unlink(missing_ok=True)
            raise


def login():
    """Start or renew one owner session while preserving existing permissions."""
    policy_path = STATE / "protonlite.json"
    if not policy_path.exists():
        setup_lite("--protonlite-rw")
        return
    policy = json.loads(policy_path.read_text())
    local = {k: policy[k] for k in lite.LOCAL_KEYS if k in policy}
    lite.validate(local)
    print("Restart keeps the current Proton account and permissions.")
    if input("Reuse saved session? [Y/n] ") == "n":
        reconnect(policy, local)
    else:
        try:
            # Unlock via the owner's terminal before starting a background process.
            if (STATE / "protonlite-recipient").exists():
                run(str(BASE / "lite-venv/bin/python"), "-I", "-B", str(BASE / "protonlite_service.py"),
                    "--unlock", cwd=STATE)
            start(restart=True, names=("protonlite",))
            probe_lite(local)
        except (OSError, ValueError, subprocess.CalledProcessError, SystemExit):
            raise SystemExit("Session unavailable. Check GPG or run vultimail-login again and decline reuse.") from None
    if policy.get("simplelogin"):
        start(names=("simplelogin",))
    print("ProtonLite connected. Run vultimail-status as the bot.")


def setup_lite(mode="--protonlite"):
    python = BASE / "lite-venv/bin/python"
    if not python.exists():
        raise SystemExit("Run the current VultiMail installer first.")
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    STATE.chmod(0o700)
    print("Experimental ProtonLite mode. Disconnect existing MCP sessions before changing backends.")
    hybrid = mode == "--hybrid"
    if hybrid:
        print("Hybrid keeps ALL existing tools and permissions, including writes.")
    if mode != "--protonlite":
        print("Full read-write access includes sending, custom folders, labels, reviewed Trash and Spam cleanup, RSVP, edits and "
              "deletions in selected services and existing SimpleLogin permissions.")
    else:
        print("Read-only access to recent INBOX headers. Other services are opt-in.")
    if input("Proceed with the owner session? [y/N] ") != "y":
        return
    authorize_setup()
    admin = ["sudo", "-n", "/usr/local/bin/vultimail-setup"]
    if mode == "--protonlite":
        blocked = json.loads(subprocess.check_output([*admin, "--lite-policy"]))
    else:
        blocked, has_aliases = json.loads(subprocess.check_output([*admin, "--rw-policy"]))
    stop_lite()
    marker = STATE / "protonlite-recipient"
    fingerprint = recipient()
    session = STATE / lite.session_name(fingerprint)
    if (STATE / "protonlite-session.json").exists():
        run(str(python), "-I", "-B", str(BASE / "protonlite_service.py"),
            "--protect", fingerprint, cwd=STATE)
    save(marker, fingerprint)
    if not session.exists() or input("Reuse saved ProtonLite session? [Y/n] ") == "n":
        print("Complete the ProtonLite CLI privately. Keep its prompts and output away from agents.")
        run(str(python), "-I", "-B", "-m", "protonlite", "--session", str(session), "login")
    calendar = input("Include Calendar? [y/N] ") == "y"
    details = json.loads(subprocess.check_output([
        str(python), "-I", "-B", str(BASE / "protonlite_service.py"),
        "--calendars" if calendar else "--identity"], cwd=STATE))
    local = {"uid": os.getuid(), "token": secrets.token_hex(32), "services": []}
    policy = dict(local, user_id=details["user_id"], blocked_senders=blocked)
    if calendar:
        rows = details["calendars"]
        for index, row in enumerate(rows, 1):
            print(index, ascii(row["name"]))
        choices = [int(v) for v in input("Calendar numbers separated by spaces (first is default): ").split()]
        if not choices or any(not 1 <= v <= len(rows) for v in choices) or len(set(choices)) != len(choices):
            raise ValueError()
        if mode == "--protonlite" and len(choices)>1:
            raise SystemExit("Select one calendar for the metadata pilot.")
        policy["calendar_id"] = rows[choices[0]-1]["id"]
        policy["calendars"] = {f"calendar-{v}":rows[v-1]["id"] for v in choices[1:]}
        local["services"].append("calendar")
    if input("Include Contacts for the entire account? [y/N] ") == "y":
        local["services"].append("contacts")
    scope = "folder including descendants" if mode != "--protonlite" else "folder for direct listings"
    folder = input(f"Drive {scope} (blank disables Drive): ").strip()
    if folder:
        relative(folder)
        policy["drive_root"] = folder
        local["services"].append("drive")
    aliases = None
    if mode != "--protonlite":
        local["folders"] = list(lite.LABELS)
        local["grants"] = [key for key, (scope, _) in lite.GRANTS.items()
                           if scope == "mail" or scope in local["services"]]
        addresses = details["senders"]
        if not addresses:
            raise SystemExit("No sending address is available on this account.")
        for i, email in enumerate(addresses, 1):
            print(i, ascii(email))
        selected = input("Sender numbers separated by spaces [1]: ").split() or ["1"]
        if any(not n.isdecimal() or not 1 <= int(n) <= len(addresses) for n in selected):
            raise SystemExit("Choose a listed sender number.")
        local["senders"] = [addresses[int(n)-1] for n in selected]
        lite.validate(local)
        policy.update(local, hybrid=hybrid)
        if folder:
            policy["shares"] = {}
            while True:
                entry = input("Optional dedicated shared Drive folder alias=path (Enter to finish): ").strip()
                if not entry:
                    break
                alias, target = entry.split("=",1)
                relative(target)
                if (not alias.isalnum() or alias in policy["shares"] or target in policy["shares"].values()
                        or (target+"/").startswith(folder+"/") or (folder+"/").startswith(target+"/")):
                    raise ValueError()
                policy["shares"][alias] = target
        if not has_aliases and input("Set up SimpleLogin now? [y/N] ") == "y":
            aliases = configure_simplelogin(attach=False)
        policy["simplelogin"] = bool(has_aliases or aliases)
    prepare_socket(lite.SOCKET.parent)
    save(STATE / "protonlite.json", json.dumps(policy))
    try:
        start(restart=True, names=("protonlite",))
        probe_lite(local)
        authorize_setup()
        payload = [local, blocked] if aliases is None else [local, blocked, aliases]
        run(*admin, "--activate-hybrid" if hybrid else "--activate-lite",
            input=json.dumps(payload), text=True)
    except BaseException:
        stop_lite()
        (STATE / "protonlite.json").unlink(missing_ok=True)
        raise
    print("ProtonLite configuration saved. Reconnect MCP and run vultimail-status as the bot.")


def main():
    os.umask(0o077)
    if os.geteuid() == 0:
        os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
        os.chdir("/")
        marker = BASE / "delegated-owner"
        if marker.is_file() and os.environ.get("SUDO_UID") == marker.read_text().strip():
            uid = int(os.environ["SUDO_UID"])
            user = pwd.getpwuid(uid)
            if grp.getgrnam("vultimail-clients").gr_gid in os.getgrouplist(user.pw_name, user.pw_gid):
                raise SystemExit("The delegated owner cannot be a bot.")
            if sys.argv[1:] == ["--save-simplelogin"] and json.loads(CONFIG.read_text()).get("backend") != "protonlite":
                raise SystemExit("Delegated SimpleLogin setup requires an active native account.")
    if os.geteuid() == 0 and sys.argv[1:] == ["--rw-policy"]:
        current = json.loads(CONFIG.read_text()) if CONFIG.exists() else {}
        print(json.dumps([previous_policy(CONFIG), bool(current.get("simplelogin"))]))
        return
    if os.geteuid() == 0 and sys.argv[1:] == ["--lite-policy"]:
        print(json.dumps(previous_policy(CONFIG)))
        return
    if os.geteuid() == 0 and sys.argv[1:] in (["--activate-lite"], ["--activate-hybrid"]):
        local, blocked, *aliases = json.load(sys.stdin)
        if local["uid"] != int(os.environ["SUDO_UID"]):
            raise ValueError()
        switch_config(activate_lite, CONFIG, local, blocked, sys.argv[1] == "--activate-hybrid", *aliases)
        return
    if os.geteuid() == 0 and sys.argv[1:] == ["--restore-lite"]:
        switch_config(restore_lite, CONFIG, int(os.environ["SUDO_UID"]))
        return
    if os.geteuid() == 0 and sys.argv[1:] == ["--merge"]:
        merge(CONFIG, json.load(sys.stdin))
        return
    if os.geteuid() == 0 and sys.argv[1:] == ["--save-simplelogin"]:
        switch_config(save_simplelogin, CONFIG, json.load(sys.stdin), int(os.environ["SUDO_UID"]))
        return
    groups = os.getgrouplist(pwd.getpwuid(os.getuid()).pw_name, os.getgid())
    if os.geteuid() == 0 or grp.getgrnam("vultimail-clients").gr_gid in groups:
        raise SystemExit("Use the separate trusted owner account without sudo.")
    private = all(os.isatty(fd) for fd in (0, 1, 2))
    if private and sys.argv[1:] in ([], ["--login"]):
        login()
        return
    if private and sys.argv[1:] in (["--protonlite"], ["--protonlite-rw"], ["--hybrid"]):
        setup_lite(sys.argv[1])
        return
    if private and sys.argv[1:] == ["--restore"]:
        print("Restoring the previous backend may re-enable writes and disconnects MCP clients.")
        if input("Restore the saved configuration? [y/N] ") != "y":
            return
        authorize_setup()
        stop_lite()
        run("sudo", "-n", "/usr/local/bin/vultimail-setup", "--restore-lite")
        (STATE / "protonlite.json").unlink(missing_ok=True)
        print("Previous configuration restored. Reconnect MCP clients.")
        return
    if sys.argv[1:] == ["--start"]:
        if (STATE / "protonlite.json").exists():
            policy = json.loads((STATE / "protonlite.json").read_text())
            names = ["protonlite"]
            if not policy.get("hybrid") and (STATE / "simplelogin.json").exists():
                sl = json.loads((STATE / "simplelogin.json").read_text())
                if policy.get("grants") or not any(sl.get(k) for k in ("write", "forwarding", "delete")):
                    names.append("simplelogin")
            start(names=names)
            if not policy.get("hybrid"):
                return
        if (STATE / "managed-bridge").exists():
            tmux = ["tmux", "-L", "vultimail"]
            if subprocess.run([*tmux, "has-session", "-t", "=bridge"],
                              stderr=subprocess.DEVNULL).returncode:
                run(*tmux, "new-session", "-d", "-s", "bridge", "/usr/local/bin/vultimail-login", "--bridge")
        names = []
        if (STATE / "carbonate.secret").exists():
            names.append("carbonate")
        if (STATE / "htpasswd").exists():
            names.append("drive")
        if (STATE / "simplelogin.json").exists():
            names.append("simplelogin")
        if names:
            start(names=names)
    elif private and sys.argv[1:] == ["--simplelogin"] and (STATE / "protonlite.json").exists():
        policy = json.loads((STATE / "protonlite.json").read_text())
        if not policy.get("grants"):
            raise SystemExit("Restore the read-only pilot before changing SimpleLogin.")
        authorize_setup()
        configure_simplelogin()
        policy["simplelogin"] = True
        save(STATE / "protonlite.json", json.dumps(policy))
        print("SimpleLogin configured. Reconnect MCP clients.")
    elif sys.argv[1:] in (["--legacy"], ["--simplelogin"]) and private:
        if (STATE / "protonlite.json").exists():
            raise SystemExit("Run vultimail-setup --restore before changing backends.")
        setup(only_simplelogin=sys.argv[1] == "--simplelogin")
    else:
        raise SystemExit("Run vultimail-setup [--legacy|--start|--simplelogin|--protonlite|--protonlite-rw|--hybrid|--restore] in a private terminal.")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Setup failed. Check local sessions and adapter settings before retrying.") from None
