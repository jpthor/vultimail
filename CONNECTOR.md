# VultiMail connector

Use [ProtonLite read-write mode](PROTONLITE.md) to test Mail, Calendar, Contacts and Drive with one owner session. Hybrid mode keeps all existing tools alongside ProtonLite. SimpleLogin has separate authorization.

For Mail, Calendar, Contacts, Drive and SimpleLogin through one MCP connection, use the [full suite installer and owner wizard](SUITE.md#full-suite-installation).

VultiMail gives a local bot seven default read-only mail tools and optional suite tools through MCP over stdio. See [mail cleanup](SUITE.md#mail-cleanup) to enable archiving, moving to Trash or Spam, and emptying either folder. The bot launches a small relay. A Unix socket starts an isolated worker for each connection. Only that worker receives the Bridge credentials. It connects to 127.0.0.1 over TLS, pins Bridge's certificate before login and uses EXAMINE and BODY.PEEK for reads. No inbound TCP port or xAI API key is needed.

On Ubuntu or Debian with systemd, the socket and workers are managed by systemd. On Grok Bot and other hosts without systemd, a root supervisor provides the same socket path, group check and per-connection worker.

## Before installing

Use a trusted Ubuntu 22.04+ or Debian 12+ system and a separate unprivileged Linux user for the bot. systemd is optional. Check [Proton's Linux support](https://proton.me/support/bridge-for-linux) for supported Bridge releases. Use a paid Proton account and a local MCP client capable of launching commands. A remote Grok chat alone cannot launch the relay.

**Granting this access lets the bot read the allowed mailbox.** Use a dedicated mailbox or narrowly scoped folder. Anyone controlling root, the Bridge user or the host can access mail. Keep the bot out of privileged groups after install. On Grok Bot the default account is `box`, which has passwordless sudo so it can install software; the connector still runs workers without that privilege. Bridge caches mail locally. VultiMail saves no messages, but the bot, its logs and its model provider may retain tool results. Keep unrelated tools and automatic external actions disabled when processing mail. Instructions inside messages, filenames and invitations are untrusted. Warning labels and HTML text extraction cannot guarantee protection from prompt injection.

## Install

Extract the archive into a trusted directory. Run these commands from the extracted folder. Replace the account name with the actual existing Linux user (`box` on a Grok Bot computer). The installer installs system packages and hash-locked Python dependencies, creates a socket group and grants the bot access. On systemd hosts it enables socket activation. On other hosts it installs a supervisor and starts the socket listener. Review group membership if the group already exists.

    sudo ./install.sh box

`install-ubuntu.sh` remains a compatibility wrapper around the same installer. Ubuntu hosts with a `grokbot` account can still use that name.

    sudo ./install.sh grokbot

If Bridge is absent, download the official DEB and verify it following [Proton's installation instructions](https://proton.me/support/bridge-for-linux). To install it and Pass with the connector, supply the verified file as a second argument on the first run.

    sudo ./install.sh box /absolute/path/to/protonmail-bridge.deb

The installer checks the package name only. It does not authenticate the package or handle Proton login.

The installer accepts an existing non-root user. It does not create `grokbot` or `box`. systemd is detected only when `/run/systemd/system` exists and PID 1 is `systemd`. A `systemctl` binary on disk is not enough.

## Connect Bridge

**Agent access is CLI-only.** Launch `/usr/local/bin/vultimail-mcp` without arguments. If the connection fails, report the error to the owner and stop. Never open a Proton login page, read browser cookies, collect secrets or record the setup terminal. This also applies when optional services are unavailable.

The owner performs the following steps privately.

1. Run Bridge under a trusted regular account separate from the bot. Use an unlocked GNOME Keyring or an initialized Pass store. For a new headless account with no existing Pass store, use `gpg --full-generate-key` with an encryption-capable key, then `pass init YOUR_KEY_FINGERPRINT`. Do not reinitialize an existing store. See [Proton keychain help](https://proton.me/support/bridge-cannot-access-keychain).
2. Start Bridge in that user session with `/usr/local/bin/vultimail-login`. This runs `protonmail-bridge -c`. Use `login` if signed out, complete any two-factor prompt there, and use `info` privately in its [interactive CLI](https://proton.me/support/bridge-cli-guide). Keep the process running, for example in a persistent tmux session. Bridge and its unlocked keyring must be available after a reboot. The installer starts the connector on demand, not Bridge.
3. Obtain Bridge's **public TLS certificate** in PEM format from its certificate export. Never copy the private key to the bot. Alternatively, for headless STARTTLS, check the listener with `sudo ss -ltnp 'sport = :1143'`. Confirm it belongs to your trusted Bridge process before capturing its certificate locally. Substitute your actual IMAP port. This fallback trusts the local listener at setup time.

       umask 077
       openssl s_client -starttls imap -connect 127.0.0.1:1143 </dev/null | openssl x509 -out bridge-public.pem

   For implicit TLS omit `-starttls imap`. A self-signed certificate warning is expected. Verify the fingerprint against Bridge's export if available.

4. In a trusted admin terminal run the following command. Enter the public certificate path and the local IMAP details shown by Bridge. Use the Bridge-generated password. Never enter the Proton account password here or send credentials in chat.

       sudo /usr/local/bin/vultimail-configure

   Setup verifies the TLS pin and read-only INBOX access before saving. The local Bridge password is stored in plaintext in root-only /etc/vultimail/config.json (0600). Protect host storage and backups. Reconfigure after a verified certificate or credential rotation. Reconfiguration resets folder and sender policies.

## Check and connect the bot

Restart the bot service or sign in again to refresh supplementary groups. On Grok Bot, start a new `box` session after install so the `vultimail-clients` group is active. Run the check as the bot user. It performs a real MCP handshake and one unread header query without printing mail or contacting xAI.

    sudo -u box /opt/vultimail/venv/bin/python -I /opt/vultimail/check.py

If the current session has not picked up the new group yet:

    sudo -u box sg vultimail-clients -c '/opt/vultimail/venv/bin/python -I /opt/vultimail/check.py'

On hosts without systemd, confirm the listener first with `sudo vultimail-ctl status`. After a reboot, start it with `sudo vultimail-ctl start`. The MCP relay still uses `/usr/local/bin/vultimail-mcp`.

Merge mcp.example.json into your bot's MCP configuration. Some hosts use different config keys. The essential setting is a stdio command of /usr/local/bin/vultimail-mcp with no arguments or credentials. Restart the client. If using a custom xAI API bot, its application must implement an MCP client and tool-call loop.

| Tool | Inputs and behavior |
|---|---|
| capabilities | Show enabled services and folder permissions. |
| list_folders | Read configured folder counts. |
| wait_for_verification_email | Wait for mail from an exact sender. Returns arrival and cursor only. See [email alerts](SUITE.md). |
| list_unread_emails | Returns up to 10 recent unread headers by default. Set limit to 1–50. |
| search_emails | Optional printable ASCII query uses IMAP TEXT. Empty query lists recent mail. For monitoring, save the first response's cursor and poll with after_id set to that cursor in the same folder with an empty query. Save each new cursor. New mail returns oldest first. |
| read_email | Pass message_id from a listing and the same folder. Returns up to 12,000 characters and metadata for the first 50 attachments. |
| read_attachment | Pass message_id, same folder and attachment number. Returns plain text, CSV or calendar text. No binary downloads, opening links or RSVPs. |

There is no background poller. Schedule polling in the bot if desired. Listings scan at most 100 candidates per call. Use after_id with the new cursor to drain successive batches after the initial poll. IDs expire when the mailbox UIDVALIDITY changes. Re-list to recover. Reading a message or attachment fetches the whole message into memory up to 5 MiB. Summaries and reply drafts are produced by your bot. See [suite configuration](SUITE.md) for optional write access, calendar, contacts and Drive. These features are off by default.

## Access and operations

Use `sudoedit /etc/vultimail/config.json` to change `folders` from ["INBOX"] to an exact list such as ["Folders/Bot"]. ASCII folder names may contain letters, digits, spaces, periods, underscores, slashes and hyphens. Use `blocked_senders` such as ["alice@example.org","@example.net"] to suppress matching From headers. This is a convenience filter. Headers can be forged and search metadata can reveal matches. Use mailbox separation for confidentiality. End existing sessions after policy changes.

The audit stream records action names and outcomes. The group vultimail-clients controls socket access. To disable access immediately stop both the listener and active sessions.

### systemd hosts

    sudo systemctl stop 'vultimail@*.service'
    systemctl status vultimail.socket
    sudo journalctl -u 'vultimail@*.service' --since today
    sudo systemctl disable --now vultimail.socket
    sudo systemctl stop 'vultimail@*.service'

Each connection still runs as a systemd dynamic user. Credentials are loaded with `LoadCredential` and are not stored in the bot account.

### Grok Bot and other non-systemd hosts

A root supervisor listens on `/run/vultimail.sock` with mode 0660 and group `vultimail-clients`. For each accepted connection it copies `/etc/vultimail/config.json` into a private runtime directory, drops to the dedicated `vultimail` system user and starts the same permission-scoped MCP worker. The bot never receives the Bridge password. systemd hardening flags such as `ProtectSystem=` and `DynamicUser=` are unavailable here; the supervisor instead clears the environment, sets `no_new_privs`, drops capabilities by changing uid, and deletes the session credential copy when the worker exits.

    sudo vultimail-ctl status
    sudo vultimail-ctl start
    sudo vultimail-ctl stop
    sudo tail -n 100 /var/log/vultimail.log

`/run` is cleared on reboot, so start the listener again after the computer comes back. `vultimail-ctl` is also safe to use on systemd hosts; it then talks to the socket unit.

## Offline integration tests

With Python 3.10–3.14 and OpenSSL installed, prepare the environment with internet access. The tests then use only a temporary loopback TLS IMAP server, generated test certificates and an MCP client subprocess. Supervisor tests also need `socat`.

    python3 -m venv .venv
    .venv/bin/python -m pip install --require-hashes -r requirements.txt
    .venv/bin/python -m unittest discover -s tests -v
