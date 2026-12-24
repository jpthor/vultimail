# VultiMail connector

**Already enrolled?** [Connect SimpleLogin from Vulti](HEADLESS.md#add-simplelogin-to-an-existing-installation) without entering the API key in a terminal or signing in to Proton again.

The bundled ProtonLite fork provides Mail, Calendar, Contacts and Drive through one owner session. The bot connects through a local MCP relay. A worker uses an authenticated Unix socket to reach the owner's service. The encrypted session stays with the owner.

## Before installing

Use a trusted VultiMail Linux archive for your architecture (x86-64 or ARM64). It includes the Blood worker and its manifest. From a source checkout, [build the worker](blood/README.md#linux-release-build) as an unprivileged user before running the full installer. A missing or mismatched build stops installation. For Python rollback, repeat your full install command with the same bot and owner plus `--python-worker`. This leaves ProtonLite as the backend.

Use Ubuntu 22.04+ or Debian 12+, a trusted owner with sudo, a separate unprivileged Linux account for the bot and an MCP client able to launch local commands. Keep the bot out of privileged groups. Anyone with unrestricted sudo can access owner files. Both systemd and standalone hosts are supported.

**Read-write setup allows sending mail and changing or deleting records.** Use a dedicated test account. The bot and model provider may retain tool results. Treat mail, filenames and invitations as untrusted data.

## Install

From a trusted copy of the package run

    sudo ./install-legacy.sh
    vultimail-login

Enter the existing bot username or pass it directly with `sudo ./install-legacy.sh box`. Review existing members of `vultimail-clients` on shared hosts. The installer installs hash-locked Python dependencies and the bundled SDK in separate environments and starts the listener. For [agent-triggered setup](ENROLLMENT.md) use the delegated installer and let the bot run `vultimail-connect` once armed. For interactive setup the owner runs the login wizard in a private terminal without sudo.

Choose an existing GPG key or press Enter to create one. Complete Proton sign-in and select services and senders. SimpleLogin can be connected during setup or later with `vultimail-setup --simplelogin`. See [native permissions and recovery](PROTONLITE.md). Continue to [check and connect the bot](#check-and-connect-the-bot).

## Grok Bot upgrade with a separate login owner

For a paired Vulti agent under `box` and no interactive owner terminal, follow [headless setup](HEADLESS.md).

When an administrator installs from `box` and the trusted login account is `protonbridge` without general sudo, specify both existing accounts. Disconnect MCP clients for the listener restart. The installer accepts explicit names without an interactive prompt.

    sudo ./install-legacy.sh box --owner protonbridge

**Schedule a short outage.** Before installing, confirm the owner has a private terminal, writable home and access to their GPG keyring. The installer archives the previous Bridge configuration as root-only `/etc/vultimail/retired-config.json` and preserves blocked senders. It leaves the separate Bridge installation and session alone. Only the native provider can serve MCP requests. After installation the owner can [arm agent enrollment](ENROLLMENT.md) as `protonbridge`. Grok then runs `vultimail-connect` as `box`. Alternatively the owner can sign in manually with `vultimail-login`.

The opt-in flag prepares the two adapter socket directories and installs `/etc/sudoers.d/vultimail-owner` for the selected UID. It permits five exact passwordless setup commands to inspect sender policy, activate native access, update approved senders, update native alias settings and reset access. This account can change which mailbox and grants the bot receives. Choose a trusted owner outside `vultimail-clients`. An unrestricted sudo-capable bot can still access owner files. Restrict the bot's administrative rights before relying on account isolation.

Run the [bot check](#check-and-connect-the-bot) after login. To revoke delegation, an administrator should remove the sudoers file first and then `/opt/vultimail/delegated-owner` before reassigning the UID. Reinstalling without the flag preserves delegation.

## Check and connect the bot

Restart the bot service or sign in again to refresh supplementary groups. On Grok Bot, start a new `box` session after install so the `vultimail-clients` group is active. Run the check as the bot user. It performs a real MCP handshake and one unread header query without printing mail or contacting xAI.

    /opt/vultimail/venv/bin/python -I /opt/vultimail/check.py
    vultimail-status

The first command checks mail. The second checks the configured services. Never switch users or elevate privileges to read mail.

On hosts without systemd, confirm the listener first with `sudo vultimail-ctl status`. After a reboot, start it with `sudo vultimail-ctl start`. The MCP relay still uses `/usr/local/bin/vultimail-mcp`.

Merge mcp.example.json into your bot's MCP configuration. Some hosts use different config keys. The essential setting is a stdio command of /usr/local/bin/vultimail-mcp with no arguments or credentials. Restart the client. If using a custom xAI API bot, its application must implement an MCP client and tool-call loop.

Use MCP discovery and `capabilities` to check the current tool set. See the [native smoke test](PROTONLITE.md#read-write-smoke-test).

## Access and operations

Before setup, administrators may supply a JSON list of sender addresses or domains such as `["@example.net"]` in `/etc/vultimail/blocked-senders.json`. The owner service loads these filters during setup. Reset and configure the account again to apply changes. Sender headers can be forged. Use mailbox separation for confidentiality.

The audit stream records action names and outcomes. The group vultimail-clients controls socket access. To disable access immediately stop both the listener and active sessions.

### systemd hosts

    sudo systemctl stop 'vultimail@*.service'
    systemctl status vultimail.socket
    sudo journalctl -u 'vultimail@*.service' --since today
    sudo systemctl disable --now vultimail.socket
    sudo systemctl stop 'vultimail@*.service'

Each connection still runs as a systemd dynamic user. Credentials are loaded with `LoadCredential` and are not stored in the bot account.

### Grok Bot and other non-systemd hosts

A root supervisor listens on `/run/vultimail.sock` with mode 0660 and group `vultimail-clients`. For each accepted connection it copies `/etc/vultimail/config.json` into a private runtime directory, drops to the dedicated `vultimail` system user and starts the same permission-scoped MCP worker. The encrypted Proton session stays in the owner account. systemd hardening flags such as `ProtectSystem=` and `DynamicUser=` are unavailable here; the supervisor instead clears the environment, sets `no_new_privs`, drops capabilities by changing uid, and deletes the session credential copy when the worker exits.

    sudo vultimail-ctl status
    sudo vultimail-ctl start
    sudo vultimail-ctl stop
    sudo tail -n 100 /var/log/vultimail.log

`/run` is cleared on reboot, so start the listener again after the computer comes back. `vultimail-ctl` is also safe to use on systemd hosts; it then talks to the socket unit.

## Offline integration tests

On Linux, install the worker dependencies and run the synthetic tests as an unprivileged user. Supervisor tests require `socat`. See [SDK integration testing](PROTONLITE.md#offline-verification) for the isolated environment.

    python3 -m venv .venv
    .venv/bin/python -m pip install --require-hashes -r requirements.txt
    .venv/bin/python -m unittest discover -s tests -v
