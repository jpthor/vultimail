# VultiMail for Ubuntu

VultiMail gives a local bot four read-only mail tools through MCP over stdio. The bot launches a small relay. A Unix socket starts an isolated systemd service for each connection. Only that service receives the Bridge credentials. It connects to 127.0.0.1 over TLS, pins Bridge's certificate before login and opens the mailbox with EXAMINE and BODY.PEEK. No inbound TCP port or xAI API key is needed.

## Before installing

Use a trusted Ubuntu system with systemd and a separate unprivileged Linux user for the bot. The installer targets Ubuntu 22.04 or newer. Check [Proton's Linux support](https://proton.me/support/bridge-for-linux) for supported Bridge releases. Use a paid Proton account and a local MCP client capable of launching commands. A remote Grok chat alone cannot launch the relay.

**Granting this access lets the bot read the allowed mailbox.** Use a dedicated mailbox or narrowly scoped folder. Anyone controlling root, the Bridge user or the host can access mail. Keep the bot out of sudo and privileged groups. Bridge caches mail locally. VultiMail saves no messages, but the bot, its logs and its model provider may retain tool results. Keep unrelated tools and automatic external actions disabled when processing mail. Instructions inside messages, filenames and invitations are untrusted. Warning labels and HTML text extraction cannot guarantee protection from prompt injection.

## Install

Extract the archive into a trusted directory. Run these commands from the extracted folder. Replace grokbot with the actual existing Linux account. The installer installs system packages and hash-locked Python dependencies, creates a socket group, grants the bot access and enables socket activation. Review group membership if the group already exists.

    sudo ./install-ubuntu.sh grokbot

If Bridge is absent, download the official DEB and verify it following [Proton's installation instructions](https://proton.me/support/bridge-for-linux). To install it and Pass with the connector, supply the verified file as a second argument on the first run.

    sudo ./install-ubuntu.sh grokbot /absolute/path/to/protonmail-bridge.deb

The installer checks the package name only. It does not authenticate the package or handle Proton login.

## Connect Bridge

1. Run Bridge under a trusted regular account separate from the bot. Use an unlocked GNOME Keyring or an initialized Pass store. For a new headless account with no existing Pass store, use `gpg --full-generate-key` with an encryption-capable key, then `pass init YOUR_KEY_FINGERPRINT`. Do not reinitialize an existing store. See [Proton keychain help](https://proton.me/support/bridge-cannot-access-keychain).
2. Start Bridge in that user session with `protonmail-bridge -c`. Use `login` and `info` in its [interactive CLI](https://proton.me/support/bridge-cli-guide). Keep the process running, for example in a persistent tmux session. Bridge and its unlocked keyring must be available after a reboot. The installer starts the connector on demand, not Bridge.
3. Obtain Bridge's **public TLS certificate** in PEM format from its certificate export. Never copy the private key to the bot. Alternatively, for headless STARTTLS, check the listener with `sudo ss -ltnp 'sport = :1143'`. Confirm it belongs to your trusted Bridge process before capturing its certificate locally. Substitute your actual IMAP port. This fallback trusts the local listener at setup time.

       umask 077
       openssl s_client -starttls imap -connect 127.0.0.1:1143 </dev/null | openssl x509 -out bridge-public.pem

   For implicit TLS omit `-starttls imap`. A self-signed certificate warning is expected. Verify the fingerprint against Bridge's export if available.

4. In a trusted admin terminal run the following command. Enter the public certificate path and the local IMAP details shown by Bridge. Use the Bridge-generated password. Never enter the Proton account password here or send credentials in chat.

       sudo /usr/local/bin/vultimail-configure

   Setup verifies the TLS pin and read-only INBOX access before saving. The local Bridge password is stored in plaintext in root-only /etc/vultimail/config.json (0600). Protect host storage and backups. Reconfigure after a verified certificate or credential rotation. Reconfiguration resets folder and sender policies.

## Check and connect the bot

Restart the bot service or sign in again to refresh supplementary groups. Run the check as the bot user. It performs a real MCP handshake and one unread header query without printing mail or contacting xAI.

    sudo -u grokbot /opt/vultimail/venv/bin/python -I /opt/vultimail/check.py

Merge mcp.example.json into your bot's MCP configuration. Some hosts use different config keys. The essential setting is a stdio command of /usr/local/bin/vultimail-mcp with no arguments or credentials. Restart the client. If using a custom xAI API bot, its application must implement an MCP client and tool-call loop.

| Tool | Inputs and behavior |
|---|---|
| list_unread_emails | Returns up to 10 recent unread headers by default. Set limit to 1–50. |
| search_emails | Optional printable ASCII query uses IMAP TEXT. Empty query lists recent mail. For monitoring, save the first response's cursor and poll with after_id set to that cursor in the same folder with an empty query. Save each new cursor. New mail returns oldest first. |
| read_email | Pass message_id from a listing and the same folder. Returns up to 12,000 characters and metadata for the first 50 attachments. |
| read_attachment | Pass message_id, same folder and attachment number. Returns plain text, CSV or calendar text. No binary downloads, opening links or RSVPs. |

There is no background poller. Schedule polling in the bot if desired. Listings scan at most 100 candidates per call. Use after_id with the new cursor to drain successive batches after the initial poll. IDs expire when the mailbox UIDVALIDITY changes. Re-list to recover. Reading a message or attachment fetches the whole message into memory up to 5 MiB. Summaries and reply drafts are produced by your bot. There are no write, send, delete or calendar modification tools.

## Access and operations

Use `sudoedit /etc/vultimail/config.json` to change `folders` from ["INBOX"] to an exact list such as ["Folders/Bot"]. ASCII folder names may contain letters, digits, spaces, periods, underscores, slashes and hyphens. Use `blocked_senders` such as ["alice@example.org","@example.net"] to suppress matching From headers. This is a convenience filter. Headers can be forged and search metadata can reveal matches. Use mailbox separation for confidentiality. End existing sessions after policy changes.

    sudo systemctl stop 'vultimail@*.service'
    systemctl status vultimail.socket
    sudo journalctl -u 'vultimail@*.service' --since today

The audit stream records action names and outcomes. The group vultimail-clients controls socket access. To disable access immediately stop both the listener and active sessions.

    sudo systemctl disable --now vultimail.socket
    sudo systemctl stop 'vultimail@*.service'

## Offline integration tests

With Python 3.10–3.14 and OpenSSL installed, prepare the environment with internet access. The tests then use only a temporary loopback TLS IMAP server, generated test certificates and an MCP client subprocess.

    python3 -m venv .venv
    .venv/bin/python -m pip install --require-hashes -r requirements.txt
    .venv/bin/python -m unittest discover -s tests -v
