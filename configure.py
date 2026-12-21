"""Run interactively as root. Only the public Bridge certificate is needed."""
import getpass
import hashlib
import json
import os
from pathlib import Path
import ssl
import tempfile

from vultimail import connect, value


def configure():
    os.umask(0o077)
    directory = Path("/etc/vultimail")
    path = directory / "config.json"
    if (directory / "before-protonlite.json").exists():
        raise SystemExit("Restore the prior configuration with vultimail-setup --restore first.")
    if path.exists() and input("Replace credentials and reset all optional services and permissions? [y/N] ") != "y":
        return
    cert = Path(input("Path to Bridge exported public PEM certificate: ").strip())
    pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
    cfg = dict(sha256=pin, port=int(input("Local Bridge IMAP port [1143]: ") or "1143"),
               tls=input("TLS mode (starttls/implicit) [starttls]: ").strip() or "starttls",
               username=input("Bridge IMAP username: ").strip(),
               password=getpass.getpass("Bridge IMAP password (not Proton password): "),
               folders=["INBOX"], blocked_senders=[])
    if not cfg["username"] or not cfg["password"]:
        raise ValueError()
    with connect(cfg) as client:
        value(client.select('"INBOX"', readonly=True))
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as out:
        json.dump(cfg, out, indent=2)
        out.write("\n")
    os.replace(out.name, path)
    print("Bridge authenticated. INBOX opened read-only. Restart connected MCP clients.")


if __name__ == "__main__":
    try:
        configure()
    except Exception:
        raise SystemExit("Setup failed. Verify the PEM, Bridge settings and read access. No changes saved.")
