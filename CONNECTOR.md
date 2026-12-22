# VultiMail connector

The bundled ProtonLite fork provides Mail, Calendar, Contacts and Drive through one owner session. The bot connects through a local MCP relay. A worker uses an authenticated Unix socket to reach the owner's service. The encrypted session stays with the owner.

## Before installing

Use Ubuntu 22.04+ or Debian 12+, a trusted owner with sudo, a separate unprivileged Linux account for the bot and an MCP client able to launch local commands. Keep the bot out of privileged groups. Anyone with unrestricted sudo can access owner files. Both systemd and standalone hosts are supported.

**Read-write setup allows sending mail and changing or deleting records.** Use a dedicated test account. The bot and model provider may retain tool results. Treat mail, filenames and invitations as untrusted data.

## Install

From a trusted copy of the package run

    sudo ./install.sh
    vultimail-login

Enter the existing bot username or pass it directly with `sudo ./install.sh box`. Review existing members of `vultimail-clients` on shared hosts. The installer installs hash-locked Python dependencies and the bundled SDK in separate environments and starts the listener. Only the owner runs the login wizard, in a private terminal without sudo.

Choose an existing GPG key or press Enter to create one. Complete Proton sign-in and select services and senders. SimpleLogin can be connected during setup or later with `vultimail-setup --simplelogin`. See [native permissions and recovery](PROTONLITE.md). Continue to [check and connect the bot](#check-and-connect-the-bot).

## Grok Bot upgrade with a separate login owner

When an administrator installs from `box` and the trusted login account is `protonbridge` without general sudo, specify both existing accounts. Disconnect MCP clients for the listener restart. The installer accepts explicit names without an interactive prompt.

    sudo ./install.sh box --owner protonbridge

The installer keeps the current Bridge configuration active. The owner must have a private terminal, writable home and access to their own GPG keyring. In that private session as `protonbridge`, the owner runs `vultimail-login` without sudo. If no private terminal is available, stay on Bridge. Do not send login prompts or codes to the bot. Existing Bridge sessions cannot authenticate the native SDK.

The opt-in flag prepares the two adapter socket directories and installs `/etc/sudoers.d/vultimail-owner` for the selected UID. It permits five exact passwordless setup commands to inspect sender policy, activate native access, update native alias settings and restore the previous configuration. This account can change which mailbox and grants the bot receives. Choose a trusted owner outside `vultimail-clients`. An unrestricted sudo-capable bot can still access owner files. Restrict the bot's administrative rights before relying on account isolation.

Use the [bot check](#check-and-connect-the-bot) after the upgrade and again after activation. The owner can run `vultimail-setup --restore` privately to return to the previous configuration. To revoke delegation, an administrator should remove the sudoers file first and then `/opt/vultimail/delegated-owner`. Do this before reassigning the UID. Reinstalling without the flag preserves an existing delegation.

## Legacy installation

Skip this section for native setup. Existing installations keep their active configuration until the owner switches it. See the [previous suite guide](SUITE.md) for Carbonate and rclone. For Bridge, verify its DEB following [Proton's instructions](https://proton.me/support/bridge-for-linux) and pass the verified file to the installer.

    sudo ./install.sh box /absolute/path/to/protonmail-bridge.deb

## Connect Bridge

**Agent access is CLI-only.** Launch `/usr/local/bin/vultimail-mcp` without arguments. If the connection fails, report the error to the owner and stop. Never open a Proton login page, read browser cookies, collect secrets or record the setup terminal. This also applies when optional services are unavailable.

The owner performs the following steps privately.

1. Run Bridge under a trusted regular account separate from the bot. Use an unlocked GNOME Keyring or an initialized Pass store. For a new headless account with no existing Pass store, use `gpg --full-generate-key` with an encryption-capable key, then `pass init YOUR_KEY_FINGERPRINT`. Do not reinitialize an existing store. See [Proton keychain help](https://proton.me/support/bridge-cannot-access-keychain).
2. Start Bridge in that user session with `/usr/local/bin/vultimail-login --bridge`. This runs `protonmail-bridge -c`. Use `login` if signed out, complete any two-factor prompt there, and use `info` privately in its [interactive CLI](https://proton.me/support/bridge-cli-guide). Keep the process running, for example in a persistent tmux session. Bridge and its unlocked keyring must be available after a reboot. The installer starts the connector on demand, not Bridge.
3. Obtain Bridge's **public TLS certificate** in PEM format from its certificate export. Never copy the private key to the bot. Alternatively, for headless STARTTLS, check the listener with `sudo ss -ltnp 'sport = :1143'`. Confirm it belongs to your trusted Bridge process before capturing its certificate locally. Substitute your actual IMAP port. This fallback trusts the local listener at setup time.

       umask 077
       openssl s_client -starttls imap -connect 127.0.0.1:1143 </dev/null | openssl x509 -out bridge-public.pem

   For implicit TLS omit `-starttls imap`. A self-signed certificate warning is expected. Verify the fingerprint against Bridge's export if available.

4. In a trusted admin terminal run the following command. Enter the public certificate path and the local IMAP details shown by Bridge. Use the Bridge-generated password. Never enter the Proton account password here or send credentials in chat.

       sudo /usr/local/bin/vultimail-configure

   Setup verifies the TLS pin and read-only INBOX access before saving. The local Bridge password is stored in plaintext in root-only /etc/vultimail/config.json (0600). Protect host storage and backups. Reconfigure after a verified certificate or credential rotation. Reconfiguration resets folder and sender policies.

## Check and connect the bot

Restart the bot service or sign in again to refresh supplementary groups. On Grok Bot, start a new `box` session after install so the `vultimail-clients` group is active. Run the check as the bot user. It performs a real MCP handshake and one unread header query without printing mail or contacting xAI.

    /opt/vultimail/venv/bin/python -I /opt/vultimail/check.py
    vultimail-status

The first command checks mail. The second checks the configured services. Never switch users or elevate privileges to read mail.

On hosts without systemd, confirm the listener first with `sudo vultimail-ctl status`. After a reboot, start it with `sudo vultimail-ctl start`. The MCP relay still uses `/usr/local/bin/vultimail-mcp`.

Merge mcp.example.json into your bot's MCP configuration. Some hosts use different config keys. The essential setting is a stdio command of /usr/local/bin/vultimail-mcp with no arguments or credentials. Restart the client. If using a custom xAI API bot, its application must implement an MCP client and tool-call loop.

Use MCP discovery and `capabilities` to check the current tool set. See the [native smoke test](PROTONLITE.md#read-write-smoke-test). The following table describes the **legacy Bridge backend**.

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

For legacy Bridge only, use `sudoedit /etc/vultimail/config.json` to change `folders` from ["INBOX"] to an exact list such as ["Folders/Bot"]. ASCII folder names may contain letters, digits, spaces, periods, underscores, slashes and hyphens. Use `blocked_senders` such as ["alice@example.org","@example.net"] to suppress matching From headers. This is a convenience filter. Headers can be forged and search metadata can reveal matches. Use mailbox separation for confidentiality. End existing sessions after policy changes.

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
