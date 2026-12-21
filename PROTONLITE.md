# Optional ProtonLite backend

Use this experimental backend to give a local agent access to selected metadata through the same VultiMail MCP command. It replaces the Bridge and DAV tool set for the duration of the pilot. The default installation is unchanged. One private ProtonLite session is used for Mail, Calendar, Contacts and Drive. SimpleLogin has separate authorization.

[ProtonLite 0.4.0](https://github.com/Maytrella007/protonlite/tree/v0.4.0) uses an unofficial API and handles decryption on the host. Its session can access much more than VultiMail exposes. Read-only enforcement happens locally. Use a dedicated test account and a trusted owner account separate from the unprivileged bot. A bot with root or unrestricted sudo can access private owner files. Protect the host and backups accordingly.

## Install and activate

1. Follow the [Linux host and bot setup](CONNECTOR.md#before-installing). From this checkout or the extracted archive, replace `box` with the existing bot user.

       sudo ./install.sh box --protonlite

   This installs a separate hash-locked Python environment in `/opt/vultimail/lite-venv`. No Bridge, Carbonate or rclone is required for this backend. The flag alone does not switch active users. It can be combined with `--full` to install both options when Bridge is available.

2. Close active MCP clients. In a private terminal as the trusted owner with sudo access, **without running the wizard as root**, run

       vultimail-setup --protonlite

   Only the owner completes ProtonLite's own CLI login and any verification. Never share the terminal, session, codes or credentials with an agent. A saved session can be reused. The wizard grants recent Inbox headers. Calendar, the contact email index and a Drive subfolder require explicit selection. A previous configuration must allow INBOX. Its blocked sender addresses and domains carry over. Review the selected account and permissions independently of any previously configured DAV resources.

3. The wizard checks the selected scopes before activating them. It saves the previous configuration at `/etc/vultimail/before-protonlite.json` with mode 0600, stops old MCP workers, switches configuration and starts the listener. Do not edit that backup. Existing provider applications can stay running independently. The pilot never falls back to them.
4. Refresh bot group membership as described in [Check and connect the bot](CONNECTOR.md#check-and-connect-the-bot). Run that check and `vultimail-status` as the bot. Reconnect the unchanged `/usr/local/bin/vultimail-mcp` command without arguments. Check `capabilities` for `backend=protonlite` and `read_only=true`. With `check_services=true`, disabled optional scopes are normal. A calendar status check verifies calendar membership, not decryption of all events.

## Scope

| Tool | Response |
| --- | --- |
| `list_unread_emails`, `search_emails` | Sender address, subject, date and unread state. Inbox only. Searches filter up to 100 recent headers locally. No message handles or cursors. |
| `list_events` | Selected calendar only. Supply both start and end in UTC, for example `20260101T000000Z` through `20260108T000000Z`. At most 31 days. Returns titles, Unix times and all-day flags. Incomplete results cannot establish availability. |
| `list_contacts`, `search_contacts` | Names and email addresses from the account-wide email index. Contacts without email may be absent. |
| `list_files` | Filenames, sizes and folder flags for direct children of the owner-selected path. Leave `folder` empty. The grant follows the configured path if a folder is replaced. |
| Existing read-only SimpleLogin | Available only if already configured without write, forwarding or deletion permissions. Otherwise the entire SimpleLogin adapter is omitted. |

Each listing returns at most 50 items. No message bodies, attachment access, file content, raw contact cards, event descriptions, mutation tools or generic API methods are exposed. Provider metadata is untrusted and may include sensitive text. The SDK can fetch more data internally than the returned page. Large indexes or slow requests can exceed the adapter deadline. An unavailable service must be reported to the owner.

## Operation and rollback

- The owner service reads `~/.config/vultimail/protonlite-session.json` (0600), which holds tokens and a derived decryption passphrase. Its separate policy file `protonlite.json` binds the account, allowed scopes, and local token. The worker gets the local token, owner UID and service names. The Linux client verifies the Unix socket peer UID before sending its token. One service process holds a lock and serializes requests. The only allowed upstream POST during service operation is session refresh.
- The systemd user service `vultimail-protonlite` starts at owner login. On standalone hosts, use `vultimail-setup --start` after reboot to start the dedicated tmux session. Start the connector listener separately with `sudo vultimail-ctl start` if needed.
- To end the pilot, close clients and privately run `vultimail-setup --restore`. This stops the pilot and restores the exact prior configuration, **including previous write permissions**. A fresh installation returns to an unconfigured state. Reconnect after verifying the backend. To change scopes or renew an expired session, restore first, then rerun setup. Keep clients disconnected during the change.
- Restoration leaves the private session for reuse. To revoke it, after stopping the pilot the owner can run `/opt/vultimail/lite-venv/bin/python -I -m protonlite --session "$HOME/.config/vultimail/protonlite-session.json" logout` privately. Remove the local session file after confirming revocation. Do not run other clients against this session while the adapter is active.

## Offline tests

With the standard connector dependencies installed, create an independent virtual environment for the SDK and run the tests as an unprivileged user.

    python3 -m venv /tmp/vultimail-lite-test
    /tmp/vultimail-lite-test/bin/python -m pip install --only-binary=:all: --require-hashes -r requirements-protonlite.txt
    VULTIMAIL_TEST_LITE_PYTHON=/tmp/vultimail-lite-test/bin/python python3 -m unittest discover -s tests -p test_protonlite.py

The integration test uses a synthetic session and a simulated upstream transport. No live authentication or account is required. See [upstream notices](deploy/PROTONLITE-NOTICES.md).
