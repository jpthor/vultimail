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
from suite import relative

BASE = Path("/opt/vultimail")
STATE = Path.home() / ".config/vultimail"
CONFIG = Path("/etc/vultimail/config.json")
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


def start(*, names, restart=False):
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
    return activate_aliases(adapter, attach=attach)


def activate_aliases(adapter, *, attach):
    print("Checking SimpleLogin API access.")
    simplelogin.client(adapter["key"]).simplelogin_stats()
    prepare_socket(simplelogin.SOCKET.parent)
    save(STATE / "simplelogin.json", json.dumps(adapter))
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


def check_attachment(path, expected, uid):
    """Compare the enrolled account and grants without returning root credentials."""
    lite.validate(expected)
    cfg = json.loads(path.read_text())
    if (expected["uid"] != uid or not expected.get("grants")
            or cfg.get("backend") != "protonlite" or cfg.get("protonlite") != expected
            or "simplelogin" in cfg):
        raise ValueError("Expected the same read-write account without SimpleLogin.")
    return cfg


def save_simplelogin(path, local, uid=None, expected=None):
    validate_simplelogin(local)
    cfg = (check_attachment(path, expected, uid) if expected is not None
           else json.loads(path.read_text()))
    if cfg.get("backend") != "protonlite" or cfg["protonlite"]["uid"] != uid or not cfg["protonlite"].get("grants"):
        raise ValueError("Use the configured read-write owner.")
    cfg["simplelogin"] = local
    save(path, json.dumps(cfg, indent=2) + "\n")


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
    if path.exists():
        raise SystemExit("An account is active. Reset its grants before changing scope.")
    policy = path.with_name("blocked-senders.json")
    blocked = json.loads(policy.read_text()) if policy.exists() else []
    if not isinstance(blocked, list) or any(not isinstance(item, str) for item in blocked):
        raise ValueError("Invalid blocked sender list.")
    return blocked


def activate_lite(path, local, blocked, aliases=None):
    lite.validate(local)
    if blocked != previous_policy(path):
        raise ValueError("Mail policy changed.")
    cfg = {"backend": "protonlite", "protonlite": local}
    if aliases is not None:
        if not local.get("grants"):
            raise ValueError()
        validate_simplelogin(aliases)
        cfg["simplelogin"] = aliases
    save(path, json.dumps(cfg, indent=2) + "\n")


def reset_lite(path, uid):
    current = json.loads(path.read_text())
    if current.get("backend") != "protonlite" or current["protonlite"]["uid"] != uid:
        raise SystemExit("No active configuration for this owner.")
    path.unlink()


def stop_service(name):
    if Path("/run/systemd/system").exists():
        subprocess.run(["systemctl", "--user", "disable", "--now", f"vultimail-{name}.service"],
                       check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["tmux", "-L", "vultimail", "kill-session", "-t", f"=vultimail-{name}"],
                   check=False, stderr=subprocess.DEVNULL)


def stop_lite():
    stop_service("protonlite")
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
        raise SystemExit("Reset account access with vultimail-setup --reset, then run vultimail-login.")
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
        setup_lite(read_only=False)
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


def setup_lite(*, read_only=True):
    python = BASE / "lite-venv/bin/python"
    if not python.exists():
        raise SystemExit("Run the current VultiMail installer first.")
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    STATE.chmod(0o700)
    print("Disconnect existing MCP sessions before setting up the account.")
    if not read_only:
        print("Full read-write access includes sending, custom folders, labels, reviewed Trash and Spam cleanup, RSVP, edits and "
              "deletions in selected services. SimpleLogin permissions are separate.")
    else:
        print("Read-only access to recent INBOX headers. Other services are opt-in.")
    if input("Proceed with the owner session? [y/N] ") != "y":
        return
    authorize_setup()
    admin = ["sudo", "-n", "/usr/local/bin/vultimail-setup"]
    blocked = json.loads(subprocess.check_output([*admin, "--policy"]))
    stop_lite()
    marker = STATE / "protonlite-recipient"
    fingerprint = recipient()
    session = STATE / lite.session_name(fingerprint)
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
        selection = input("Calendar numbers separated by spaces (first is default, * selects all for read-write): ").strip()
        choices = list(range(1, len(rows)+1)) if selection == "*" and not read_only else [int(v) for v in selection.split()]
        if not choices or any(not 1 <= v <= len(rows) for v in choices) or len(set(choices)) != len(choices):
            raise ValueError()
        if read_only and len(choices)>1:
            raise SystemExit("Select one calendar for read-only access.")
        policy["calendar_id"] = rows[choices[0]-1]["id"]
        policy["calendars"] = {f"calendar-{v}":rows[v-1]["id"] for v in choices[1:]}
        local["services"].append("calendar")
    if input("Include Contacts for the entire account? [y/N] ") == "y":
        local["services"].append("contacts")
    scope = "folder including descendants" if not read_only else "folder for direct listings"
    folder = input(f"Drive {scope} (/ for Drive root, blank disables Drive): ").strip()
    if folder:
        if folder != "/":
            relative(folder)
        policy["drive_root"] = folder
        local["services"].append("drive")
    aliases = None
    if not read_only:
        local["folders"] = list(lite.LABELS)
        local["grants"] = [key for key, (scope, _) in lite.GRANTS.items()
                           if key not in OPTIONAL_GRANTS and (scope == "mail" or scope in local["services"])]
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
        policy.update(local)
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
        if input("Set up SimpleLogin now? [y/N] ") == "y":
            aliases = configure_simplelogin(attach=False)
        policy["simplelogin"] = bool(aliases)
    activate_account(local, policy, blocked, aliases)
    if not read_only:
        print("Optional permissions remain off. Use vultimail-setup --filters, --schedule or --calendar-admin privately.")


def activate_account(local, policy, blocked, aliases):
    admin = ["sudo", "-n", "/usr/local/bin/vultimail-setup"]
    prepare_socket(lite.SOCKET.parent)
    save(STATE / "protonlite.json", json.dumps(policy))
    try:
        start(restart=True, names=("protonlite",))
        probe_lite(local)
        authorize_setup()
        payload = [local, blocked] if aliases is None else [local, blocked, aliases]
        run(*admin, "--activate-lite",
            input=json.dumps(payload), text=True)
    except BaseException:
        stop_lite()
        (STATE / "protonlite.json").unlink(missing_ok=True)
        raise
    print("ProtonLite configuration saved. Reconnect MCP and run vultimail-status as the bot.")


def setup_lock():
    import fcntl
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    if STATE.is_symlink() or STATE.stat().st_uid != os.getuid():
        raise PermissionError()
    STATE.chmod(0o700)
    lock = (STATE / "setup.lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException:
        lock.close()
        raise
    return lock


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
        action = sys.argv[1:]
        uid = int(os.environ["SUDO_UID"])
        if action == ["--policy"]:
            print(json.dumps(previous_policy(CONFIG)))
        elif action == ["--activate-lite"]:
            local, blocked, *aliases = json.load(sys.stdin)
            if local["uid"] != uid or len(aliases) > 1:
                raise ValueError()
            switch_config(activate_lite, CONFIG, local, blocked, *aliases)
        elif action == ["--reset-lite"]:
            switch_config(reset_lite, CONFIG, uid)
        elif action == ["--save-senders"]:
            data = json.load(sys.stdin)
            if set(data) != {"expected", "senders"}:
                raise ValueError()
            check_senders(CONFIG, uid, **data)
            switch_config(save_senders, CONFIG, uid, data["expected"], data["senders"])
        elif len(action) == 1 and action[0] in SAVE_OPTIONS:
            option = SAVE_OPTIONS[action[0]]
            data = json.load(sys.stdin)
            if set(data) != {"expected", "enabled"}:
                raise ValueError()
            option_config(CONFIG, uid, **data, option=option)
            switch_config(save_option, CONFIG, uid, data["expected"], data["enabled"], option)
        elif action == ["--save-simplelogin"]:
            data = json.load(sys.stdin)
            if isinstance(data, dict) and set(data) == {"expected", "attach"}:
                check_attachment(CONFIG, data["expected"], uid)
                if data["attach"] is not None:
                    switch_config(save_simplelogin, CONFIG, data["attach"], uid, data["expected"])
            else:
                switch_config(save_simplelogin, CONFIG, data, uid)
        else:
            raise SystemExit("Use vultimail-login privately without sudo.")
        return
    groups = os.getgrouplist(pwd.getpwuid(os.getuid()).pw_name, os.getgid())
    if os.geteuid() == 0 or grp.getgrnam("vultimail-clients").gr_gid in groups:
        raise SystemExit("Use the separate trusted owner account without sudo.")
    # The enrollment process holds setup_lock while waiting for this response.
    if sys.argv[1:] == ["--verify"] and delegated():
        import verification
        verification.confirm(STATE)
        return
    with setup_lock():
        owner_action()


def calendar_selection(policy, rows, numbers):
    """Keep surviving secondary aliases stable and never recycle a removed slot."""
    if (
        not numbers
        or len(set(numbers)) != len(numbers)
        or any(not 1 <= n <= len(rows) for n in numbers)
    ):
        raise SystemExit("Select distinct calendar numbers from the list.")
    chosen = [rows[n - 1]["id"] for n in numbers]
    previous = policy.get("calendars", {})
    reverse = {value: key for key, value in previous.items()}
    next_alias = max(
        [
            1,
            policy.get("calendar_high_water", 1),
            *(int(key.removeprefix("calendar-")) for key in previous),
        ]
    )
    aliases = {}
    for value in chosen[1:]:
        alias = reverse.get(value)
        if not alias:
            next_alias += 1
            alias = f"calendar-{next_alias}"
        aliases[alias] = value
    return dict(
        policy, calendar_id=chosen[0], calendars=aliases, calendar_high_water=next_alias
    )


def owner_inventory(policy, flag):
    # The existing adapter owns the session lock. Release it briefly to read
    # account metadata, then bring it back before the owner reviews anything.
    stop_lite()
    try:
        data = json.loads(
            subprocess.check_output(
                [
                    str(BASE / "lite-venv/bin/python"),
                    "-I",
                    "-B",
                    str(BASE / "protonlite_service.py"),
                    flag,
                ],
                cwd=STATE,
                timeout=90,
            )
        )
    finally:
        start(names=("protonlite",))
    if data.get("user_id") != policy["user_id"]:
        raise SystemExit("Different Proton account. No changes made.")
    return data


def calendar_inventory(policy):
    rows = owner_inventory(policy, "--calendar-inventory")["calendars"]
    ids = [row["id"] for row in rows]
    if (
        not ids
        or len(set(ids)) != len(ids)
        or not all(isinstance(v, str) and v for v in ids)
    ):
        raise SystemExit("Missing or ambiguous calendar inventory.")
    return rows


def validate_senders(local, uid, senders):
    lite.validate(local)
    if local["uid"] != uid or "send" not in local.get("grants", []):
        raise ValueError("Requires the enrolled owner and an existing send grant.")
    lite.validate(dict(local, senders=senders))
    if len({address.casefold() for address in senders}) != len(senders):
        raise ValueError("Ambiguous sender list.")


def check_senders(path, uid, expected, senders):
    validate_senders(expected, uid, senders)
    cfg = json.loads(path.read_text())
    if cfg.get("backend") != "protonlite" or cfg.get("protonlite") != expected:
        raise ValueError("Connector configuration changed.")
    return cfg


def save_senders(path, uid, expected, senders):
    # Recheck after stopping existing workers. Preserve all unrelated root settings.
    cfg = check_senders(path, uid, expected, senders)
    cfg["protonlite"]["senders"] = senders
    save(path, json.dumps(cfg, indent=2) + "\n")


def refresh_senders():
    path = STATE / "protonlite.json"
    original = path.read_text()
    policy = json.loads(original)
    local = {k: policy[k] for k in lite.LOCAL_KEYS if k in policy}
    lite.validate(local)
    if (local["uid"] != os.getuid() or not policy.get("user_id")
            or "send" not in local.get("grants", [])):
        raise SystemExit("Requires the enrolled owner and an existing send grant.")
    print("Pause sync, finish writes and disconnect clients. This restarts ProtonLite.")
    if input("Read available sending addresses? [y/N] ") != "y":
        return
    addresses = owner_inventory(policy, "--identity")["senders"]
    validate_senders(local, os.getuid(), addresses)
    for number, address in enumerate(addresses, 1):
        print(number, ascii(address))
    print("Select all senders to keep. Omitted addresses lose sending access for all clients.")
    raw = input("Sender numbers separated by spaces, or Enter to cancel: ").split()
    if not raw:
        return
    choices = {str(i): address for i, address in enumerate(addresses, 1)}
    if len(set(raw)) != len(raw) or any(n not in choices for n in raw):
        raise SystemExit("Choose distinct listed numbers. No changes made.")
    selected = [choices[n] for n in raw]
    print("Current", ascii(local["senders"]))
    print("Proposed", ascii(selected))
    if selected == local["senders"]:
        print("Already selected. No changes made.")
        return
    if input("Replace the approved senders? Type APPLY to confirm: ") != "APPLY":
        return
    apply_mail_change(path, original, policy, local, {"senders": selected},
                      "--save-senders", {"senders": selected})
    print("Approved senders updated. Reconnect clients and verify from_addresses.")


OPTIONAL_GRANTS = {
    "filters": "manage server rules and file reviewed historical messages",
    "schedule": "schedule future email from approved senders",
    "calendar_admin": "inspect and change calendar sharing, respond to incoming shares and change preferences",
}
OPTIONS = {"--" + key.replace("_", "-"): key for key in OPTIONAL_GRANTS}
SAVE_OPTIONS = {"--save" + flag[1:]: key for flag, key in OPTIONS.items()}


def option_grants(local, uid, enabled, option="filters"):
    lite.validate(local)
    grants = local.get("grants", [])
    if (type(enabled) is not bool or local["uid"] != uid
            or (enabled and not lite.providers.WRITES.intersection(grants))
            or option not in OPTIONAL_GRANTS
            or (enabled and option == "schedule" and "send" not in grants)
            or (enabled and option == "calendar_admin" and
                ("calendar" not in local["services"] or "event_edit" not in grants))
            or (option in grants) == enabled):
        raise ValueError("Expected an existing writable owner and an optional grant change.")
    return [*grants, option] if enabled else [g for g in grants if g != option]


def option_config(path, uid, expected, enabled, option):
    # Accept only the requested boolean change against an exact live enrollment.
    cfg = json.loads(path.read_text())
    if cfg.get("backend") != "protonlite" or cfg.get("protonlite") != expected:
        raise ValueError("Connector configuration changed.")
    cfg["protonlite"]["grants"] = option_grants(expected, uid, enabled, option)
    return cfg


def save_option(path, uid, expected, enabled, option="filters"):
    save(path, json.dumps(option_config(path, uid, expected, enabled, option), indent=2) + "\n")


def configure_option(option="filters"):
    path = STATE / "protonlite.json"
    original = path.read_text()
    policy = json.loads(original)
    local = {k: policy[k] for k in lite.LOCAL_KEYS if k in policy}
    if not policy.get("user_id"):
        raise SystemExit("Missing enrolled account.")
    enabled = option not in local.get("grants", [])
    grants = option_grants(local, os.getuid(), enabled, option)
    print("Pause sync and disconnect MCP clients. This restarts ProtonLite.")
    print(f"When enabled, all connector clients can {OPTIONAL_GRANTS[option]}.")
    action = "ENABLE" if enabled else "DISABLE"
    if input(f"Type {action} to {action.lower()} {option}, or Enter to cancel: ") != action:
        return
    apply_mail_change(path, original, policy, local, {"grants": grants},
                      "--save-" + option.replace("_", "-"), {"enabled": enabled})
    print("Optional permission updated. Reconnect clients and check capabilities.")


def apply_mail_change(path, original, policy, local, changes, command, fields):
    authorize_setup()
    if path.read_text() != original:
        raise SystemExit("Configuration changed. No changes made.")
    stop_lite()
    try:
        save(path, json.dumps(dict(policy, **changes)))
        start(names=("protonlite",))
        updated = dict(local, **changes)
        probe_lite(updated)
        if fields.get("enabled") and command == "--save-filters":
            lite.call(updated, "list_filters", offset=0, limit=1)
        if fields.get("enabled") and command == "--save-calendar-admin":
            lite.call(updated, "calendar_access", calendar="default")
        run("sudo", "-n", "/usr/local/bin/vultimail-setup", command,
            input=json.dumps({"expected": local, **fields}), text=True)
    except BaseException:
        stop_lite()
        save(path, original)
        start(names=("protonlite",))
        raise SystemExit(
            "Permission update failed. Previous owner policy restored. Verify connector status."
        ) from None


def check_calendar_service(local, expected):
    for attempt in range(60):
        try:
            result = lite.call(local, "list_calendars")
            break
        except (FileNotFoundError, ConnectionRefusedError):
            if attempt == 59:
                raise
            time.sleep(0.25)
    if result.get("connected") is not True or set(result["calendars"]) != {
        "default",
        *expected,
    }:
        raise ValueError("Calendar list did not match")
    if lite.call(local, "probe", service="calendar").get("ok") is not True:
        raise ValueError("Calendar probe failed")


def refresh_calendars():
    path = STATE / "protonlite.json"
    original = path.read_text()
    policy = json.loads(original)
    local = {k: policy[k] for k in lite.LOCAL_KEYS if k in policy}
    lite.validate(local)
    if (
        local["uid"] != os.getuid()
        or not policy.get("user_id")
        or not policy.get("calendar_id")
        or "calendar" not in local["services"]
        or "event_edit" not in local.get("grants", [])
    ):
        raise SystemExit("Requires existing owner enrollment with read-write Calendar.")
    print("Pause sync and finish any active writes. This briefly restarts ProtonLite.")
    print(
        "Calendar permissions apply to all connected clients. Stop any CalDAV sync first."
    )
    if input("Read available calendars? [y/N] ") != "y":
        return
    rows = calendar_inventory(policy)
    by_id = {row["id"]: row for row in rows}
    current = {"default": policy["calendar_id"], **policy.get("calendars", {})}

    def describe(value):
        row = by_id.get(value)
        if row is None:
            return "(unavailable)"
        return f"{ascii(row['name'])}  owner {ascii(row.get('owner') or 'unknown')}  ID prefix {ascii(value[:12])}"

    for i, row in enumerate(rows, 1):
        print(i, describe(row["id"]))
    print(
        "Enter the complete selection, default first. Omitted calendars lose connector access."
    )
    raw = input("Calendar numbers separated by spaces, or Enter to cancel: ").strip()
    if not raw:
        return
    try:
        numbers = [int(v) for v in raw.split()]
    except ValueError:
        raise SystemExit("Use calendar numbers only. No changes made.") from None
    updated = calendar_selection(policy, rows, numbers)
    proposed = {"default": updated["calendar_id"], **updated["calendars"]}
    for label, mapping in (("Current", current), ("Proposed", proposed)):
        print(label)
        for alias, value in mapping.items():
            print(" ", alias, describe(value))
    if proposed == current:
        check_calendar_service(local, updated["calendars"])
        print("Already selected. No changes made.")
        return
    if (
        input("Replace the connector calendar selection? Type APPLY to confirm: ")
        != "APPLY"
    ):
        return
    if path.read_text() != original:
        raise SystemExit("Configuration changed. No changes made.")
    stop_lite()
    try:
        save(path, json.dumps(updated))
        start(names=("protonlite",))
        check_calendar_service(local, updated["calendars"])
    except BaseException:
        stop_lite()
        save(path, original)
        start(names=("protonlite",))
        raise SystemExit(
            "Calendar refresh failed. Previous policy restored. Verify connector status."
        ) from None
    print("Calendar selection verified. Reconnect clients and refresh DAV discovery.")


def owner_action():
    private = all(os.isatty(fd) for fd in (0, 1, 2))
    if sys.argv[1:] in (["--approve-headless","--service-key"], ["--approve-headless","--unlocked-key"],
                        ["--approve-headless","--simplelogin"]):
        import enrollment
        enrollment.arm(headless=sys.argv[2])
        return
    if private and len(sys.argv) == 2 and sys.argv[1] in OPTIONS:
        configure_option(OPTIONS[sys.argv[1]])
        return
    if private and sys.argv[1:] == ["--refresh-senders"]:
        refresh_senders()
        return
    if private and sys.argv[1:] == ["--refresh-calendars"]:
        refresh_calendars()
        return
    if private and sys.argv[1:] == ["--disarm-agent"]:
        import enrollment
        enrollment.disarm()
        return
    if private and sys.argv[1:] == ["--arm-agent"]:
        import enrollment
        os.environ["GPG_TTY"] = os.ttyname(0)
        enrollment.arm()
        return
    if private and sys.argv[1:] in ([], ["--login"]):
        login()
        return
    if private and sys.argv[1:] == ["--read-only"]:
        setup_lite()
        return
    if private and sys.argv[1:] == ["--reset"]:
        print("Reset disconnects MCP clients and removes the active grants.")
        if input("Reset account access? [y/N] ") != "y":
            return
        authorize_setup()
        stop_lite()
        run("sudo", "-n", "/usr/local/bin/vultimail-setup", "--reset-lite")
        (STATE / "protonlite.json").unlink(missing_ok=True)
        print("Access reset. Run vultimail-login to reconnect.")
        return
    if sys.argv[1:] == ["--start"]:
        policy = json.loads((STATE / "protonlite.json").read_text())
        names = ["protonlite"]
        if policy.get("simplelogin"):
            names.append("simplelogin")
        start(names=names)
    elif private and sys.argv[1:] == ["--simplelogin"] and (STATE / "protonlite.json").exists():
        policy = json.loads((STATE / "protonlite.json").read_text())
        if not policy.get("grants"):
            raise SystemExit("Reset read-only access before changing SimpleLogin.")
        authorize_setup()
        configure_simplelogin()
        policy["simplelogin"] = True
        save(STATE / "protonlite.json", json.dumps(policy))
        print("SimpleLogin configured. Reconnect MCP clients.")
    else:
        raise SystemExit("Run vultimail-setup [--arm-agent|--disarm-agent|--start|--simplelogin|--filters|--schedule|--calendar-admin|--refresh-senders|--refresh-calendars|--read-only|--reset] in a private terminal.")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Setup failed. Check local sessions and adapter settings before retrying.") from None
