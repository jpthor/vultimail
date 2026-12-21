# ProtonLite read-write testing

The [jpthor fork](https://github.com/jpthor/protonlite/tree/2bbe43b4b74abc58acee54570136c2401ebe4056) runs in a separate owner process. One ProtonLite sign-in covers Mail, Calendar, Contacts and Drive. SimpleLogin uses a separate API authorization. The bot always uses the same local MCP command.

## Choose a mode

| Owner command | What the bot gets |
| --- | --- |
| `vultimail-setup --protonlite-rw` | Read-write tools for Mail and the selected services. No Bridge, Carbonate or rclone required. |
| `vultimail-setup --hybrid` | Every tool in the existing configuration plus the read-write ProtonLite tools with a `protonlite_` prefix. Requires a configured Bridge backend. |
| `vultimail-setup --protonlite` | The original read-only pilot. Recent Inbox headers and optional calendar summaries, contact index and file names. No bodies, handles or writes. Only an existing read-only SimpleLogin configuration is included. |

For a complete regression test, use hybrid mode. The fully enabled offline fixture exposes 67 original tools with unchanged schemas and annotations, plus 31 ProtonLite tools. Actual counts depend on the configured permissions. Hybrid uses the existing providers for unprefixed tools. The two accounts can differ. Never interchange IDs, send the same operation to both providers or switch providers to retry a failure.

## Install on Debian or Ubuntu

1. Follow the [host prerequisites](CONNECTOR.md#before-installing). As the trusted owner, install the optional adapter from the extracted package. Replace `box` with the bot's Linux account.

       sudo ./install.sh box --protonlite

   The installer includes GnuPG, a [pinned fork wheel](vendor/README.md) and an isolated Python environment. It downloads hash-locked dependencies. For hybrid on a new host, include `--full`, install Bridge as described in CONNECTOR.md, and configure the original suite first. The installer alone does not grant access.

2. Close MCP clients. If a pilot is already active, run `vultimail-setup --restore` before switching. Use a private terminal under the separate trusted owner account, without sudo for the wizard. For direct testing run

       vultimail-setup --protonlite-rw

   Use the full fingerprint of a trusted local GPG encryption key. The corresponding private key must be usable by the owner's GPG agent when the service starts. If you need a dedicated test key, create one privately with `gpg --full-generate-key` and find its fingerprint with `gpg --list-secret-keys --fingerprint`. Complete any Proton login prompts privately. Never share terminal output, verification codes or credentials with an agent.

3. Choose a calendar, whether to include the account's contacts, an existing Drive subfolder and the allowed sender addresses. Both read-write modes enable sending and changes across all six supported mail folders. They grant creation, editing and deletion for the selected services. Existing blocked senders carry over. An existing configuration must allow INBOX. Existing SimpleLogin permissions carry over. The wizard offers separate SimpleLogin setup if needed.

4. The wizard probes reads, saves the prior configuration in `/etc/vultimail/before-protonlite.json` with mode 0600, switches the listener and retires existing workers. Reconnect using the [bot check](CONNECTOR.md#check-and-connect-the-bot). Run `vultimail-status` as the bot. Inspect `capabilities(check_services=true)` and, in hybrid mode, `protonlite_capabilities`. A successful check does not exercise writes.

## Read-write smoke test

Use disposable records and a dedicated test account. Start with drafts and new items. Check provider state before repeating a failed or timed-out write. A timeout may follow a successful submission.

- **Mail** — Search or list up to 50 of the latest 100 headers in INBOX, Archive, Spam, Trash, Sent or Drafts. Use the returned handle and original folder together. Handles expire on restart or eviction. Read plain text, download an attachment, mark read or unread, star, archive or move a message. Delete moves to Trash. Save an unsent draft and inspect it. Sending requires approval of the exact sender, recipients, content and attachments. A reply uses the original handle. To attach files, map direct Drive filenames to the SHA-256 digests returned by download.
- **Calendar** — Create a test event without attendees. List events in a UTC window of at most 31 days using values such as `20261221T090000Z`. Get the event by its handle and pass its snapshot to update or delete. A recurring event handle targets the whole series. Timing changes and deletion exclude recurring events and events with attendees. All-day time changes are excluded. Incomplete lists cannot establish availability.
- **Contacts** — Create a contact with an email, search the email index and call `get_contact`. Use its snapshot to edit a note, then read back the result. Supplied lists replace the corresponding fields. Contact deletion is permanent and requires explicit approval.
- **Drive** — List direct children of the chosen folder. Create a text file, download it, and use the handle from a fresh listing for rename or trash. You can also create a directory or save an attachment to a new file. The scope follows the selected folder path. Transfers are bounded at 5 MiB, requests at 256 KiB and message text at 12,000 characters.
- **SimpleLogin** — Existing alias tools retain their own permissions. Use the unprefixed tools in both modes.

## Remaining differences

The SDK uses unofficial APIs. Contact and event snapshots and Drive link/revision checks detect changes visible at the last read. They cannot prevent a race after that read. Use original DAV tools in hybrid mode for conditional writes. Use original tools for IMAP arrival cursors, full searches, copy, forwarding, folder management, reviewed Trash and Spam cleanup, RSVP, availability, contact groups and merges, nested Drive operations, version history, restore and shared destinations. Permanent mail cleanup always requires a current preview and explicit owner approval for the exact eligible set.

The owner service stores the encrypted session in `~/.config/vultimail/protonlite-session.FINGERPRINT.gpg`. It migrates an earlier 0600 JSON session after checking an encrypted round trip. Protect older backups separately. The service binds the local policy to the session account, checks requests independently of MCP discovery and serializes access. The MCP worker receives a local capability token. It never receives the ProtonLite session. The SDK and its dependencies still handle decryption, including the prerelease PGPy13 dependency. Offline tests do not establish live reliability or cryptographic correctness.

## Restart and rollback

The systemd user service starts at owner login. On standalone hosts run `vultimail-setup --start` after reboot and start the listener with `sudo vultimail-ctl start` if needed. If the key is locked or a service is unavailable, stop and ask the owner to check setup.

To change modes or end the test, disconnect clients and privately run `vultimail-setup --restore`. It stops the adapter and restores the prior configuration and permissions. A fresh installation returns to an unconfigured state. The encrypted session remains available for reuse. To revoke it after stopping the adapter, the owner can run the following privately.

    state="$HOME/.config/vultimail"
    fingerprint=$(cat "$state/protonlite-recipient")
    /opt/vultimail/lite-venv/bin/python -I -m protonlite --session "$state/protonlite-session.$fingerprint.gpg" logout

## Offline verification

With VultiMail's Python dependencies active, use a separate SDK environment and an unprivileged account.

    python3 -m venv /tmp/vultimail-lite-test
    /tmp/vultimail-lite-test/bin/python -m pip install --only-binary=:all: --require-hashes -r requirements-protonlite.txt
    VULTIMAIL_TEST_LITE_PYTHON=/tmp/vultimail-lite-test/bin/python python3 -m unittest discover -s tests -p test_protonlite.py

The integration test uses synthetic messages, mocked HTTP and a temporary keyring when GnuPG is available.
