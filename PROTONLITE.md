# Native ProtonLite setup

**Already enrolled?** [Connect SimpleLogin from Vulti](HEADLESS.md#add-simplelogin-to-an-existing-installation) without entering the API key in a terminal or signing in to Proton again.

[The bundled fork](vendor/README.md) is the only bundled provider. It runs as the trusted owner in a separate Python environment. Bridge, Carbonate and rclone are unnecessary for this path.

## Install

Follow the [host prerequisites](CONNECTOR.md#before-installing) and close MCP clients. From the extracted directory run

    sudo ./install.sh
    vultimail-login

For an installer running as the bot with a separate, non-admin login owner, follow the [Grok Bot upgrade instructions](CONNECTOR.md#grok-bot-upgrade-with-a-separate-login-owner).

1. Enter the existing unprivileged bot account. Run the login wizard as the separate trusted owner, without sudo. Confirm read-write access. For metadata only use `vultimail-setup --read-only` instead.
2. Press Enter to create a GnuPG encryption key, or enter an existing trusted key's full fingerprint. Complete Proton sign-in privately. Keep the terminal, keyring, session files and verification codes away from agents.
3. Select calendar numbers (first is `default`, others are `calendar-N`), the account's contacts, a Drive folder including descendants and sending addresses by number. Enter shared destinations as `alias=path` for existing dedicated shared folders outside that tree. Press Enter to finish. SimpleLogin uses its own API authorization. It can also be configured later with `vultimail-setup --simplelogin`.
4. The wizard checks the selected services, saves the approved permissions and restarts the listener. Follow the [bot check](CONNECTOR.md#check-and-connect-the-bot). Run `vultimail-status` as the bot. Configure `/usr/local/bin/vultimail-mcp` without arguments or credentials. Discover tools and inspect `capabilities(check_services=true)`. These checks do not exercise writes.

Use `vultimail-setup --reset` before changing grants. Never exchange account handles or switch providers on failure.

## Read-write smoke test

Use disposable records. The default wizard grants access to all six system folders, top-level mail folders and labels, sending and reviewed permanent cleanup. It enables changes to selected services. A timed-out request may have reached the provider. Inspect current state before retrying.

- **Mail** — Filter sender and subject across 100-header pages. Set `full_text=true` to include decrypted bodies in batches of ten. Use `next_offset` before advancing when `more_pages` is true. Use the initial unfiltered cursor as `after_id` in the same folder to poll. If the anchor leaves the latest 100 messages, re-list. Arrival checks report a sender match without returning codes. The original folder and message handle are required together. Handles expire on restart or eviction.
- **Sending** — Save a draft first. Get approval for the exact sender, recipients, content and attachments before sending. Map Drive paths to reviewed SHA-256 digests. Replies preserve the parent. Forwards default to reviewed text. After approval of all contents, `forward_as_message` builds an EML with message text and attachments. Calendar reply attachments accept METHOD:REPLY.
- **Cleanup** — Delete moves one message to Trash. To permanently empty Trash or Spam, call the matching tool without confirmation. Report the eligible count. Only after explicit owner approval submit that preview to the same tool. A preview expires in ten minutes and is single use. The owner process rechecks eligible IDs, sends batches of at most 100 with CurrentLabelID and checks the remaining set after each batch. A change or partial failure requires inspection and fresh approval. Blocked senders are excluded. There is no unconditional empty operation.
- **Calendar** — Use paired UTC bounds such as `20261221T090000Z` and `20261221T100000Z`. For a weekly local `create_event`, pass `start=20261123T180000`, `end=20261123T190000`, `timezone=Australia/Sydney` and `rrule=FREQ=WEEKLY;BYDAY=MO`. Submit one series per call. `save_event` accepts a single master VEVENT and resolves TZID from the system IANA database, ignoring embedded timezone definitions. Select an event by handle. Read its snapshot and verify the organizer and exact attendee before RSVP. Accepted, tentative and declined apply to a series master. The service reads back attendee status. Scheduling may notify the organizer. The tool sends no separate email. Busy checks use the approved address's provider schedule, not a single event listing. A failed request means unknown availability.
- **Contacts** — Use `list_contact_records` with the contact details grant for all contacts, including those without email. The older `list_contacts` and `search_contacts` tools search the email index. Legacy cards without UIDs get stable local identifiers for reads. Unsupported layouts remain protected from replacement. Read the individual record for its current snapshot before an edit. See [Android contact import](IMPORT.md). Group membership uses indexed email addresses. Merge imports distinct email, telephone, address and URL data and leaves the source intact. Contact deletion is permanent.
- **Drive** — List, search and use relative paths. Supply the reviewed file_id as etag for management tools. Test snapshots, recovery and restore using new paths. VultiMail Recovery and VultiMail Versions are folders inside the selected tree. Provider Trash is separate. Confirm a directory's entire contents before permanent deletion. Publishing copies requires approval for the exact file and shared destination. Unsharing cannot recall downloaded copies.
- **SimpleLogin** — Check the authorized alias operations separately. Confirm the exact address and destination before forwarding changes or deletion.

## Compatibility and limits

The fully enabled native registry includes every original MCP tool name. Inputs and storage semantics differ. Use the schemas discovered on the active server. The SDK uses unofficial APIs and offline tests do not verify the live provider. Contact and event snapshots, file revisions and source labels narrow write races. Client-side reads cannot guarantee server-side atomicity.

Mail copy adds a label to the same message. Plain-text forwards reject bodies over 12,000 characters. EML reconstruction does not preserve original transport headers. The iCalendar editor preserves existing series and supports text edits. Use typed operations for timing and RSVP. Complex new components or ambiguous edits may be refused. Directory copies are bounded to 100 descendants. File transfers are limited to 5 MiB each. Replacing a file moves the old link into Versions and uploads a new link. Inspect both locations if the operation fails. The service has a 40-second operation deadline.

The encrypted session is stored under `~/.config/vultimail/protonlite-session.FINGERPRINT.gpg`. Protect backups and the owner's GPG keyring. The SDK depends on a prerelease PGPy13 library. The worker receives a local token and grants. The owner process independently checks authorization.

## Restart and reset

Run `vultimail-login` again to restart with the saved session or decline reuse for a fresh sign-in. The account and approved senders must match. If probing fails, the previous encrypted file is restored.

The systemd user service starts at owner login. On standalone hosts run `vultimail-setup --start` after reboot and start the listener with `sudo vultimail-ctl start` if needed. If the key is locked or a service is unavailable, stop and ask the owner to check setup.

To disconnect the account, close clients and privately run `vultimail-setup --reset`. This stops the Proton provider and removes the active connector grants. It never reactivates an older backend. The encrypted session remains available for reuse. To revoke it after stopping the adapter, the owner can run the following privately.

    state="$HOME/.config/vultimail"
    fingerprint=$(cat "$state/protonlite-recipient")
    /opt/vultimail/lite-venv/bin/python -I -m protonlite --session "$state/protonlite-session.$fingerprint.gpg" logout

## Offline verification

With VultiMail's Python dependencies active, use a separate SDK environment and an unprivileged account.

    python3 -m venv /tmp/vultimail-lite-test
    /tmp/vultimail-lite-test/bin/python -m pip install --only-binary=:all: --require-hashes -r requirements-protonlite.txt
    VULTIMAIL_TEST_LITE_PYTHON=/tmp/vultimail-lite-test/bin/python python3 -m unittest discover -s tests -p test_protonlite.py

The integration test uses synthetic messages, mocked HTTP and a temporary keyring when GnuPG is available.
