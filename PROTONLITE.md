> **Legacy reference.** These instructions describe the [previous implementation](https://github.com/jpthor/vultimail/tree/1952659). The current branch uses the [native installer](native/README.md) and [private enrollment](proton/ENROLLMENT.md). Check [current coverage](native/COVERAGE.md) before using any workflow.

# Native ProtonLite setup

**Already enrolled?** [Connect SimpleLogin from Vulti](HEADLESS.md#add-simplelogin-to-an-existing-installation) without entering the API key in a terminal or signing in to Proton again.

[The bundled fork](vendor/README.md) is the only bundled provider. It runs as the trusted owner in a separate Python environment. Bridge, Carbonate and rclone are unnecessary for this path.

## Install

Follow the [host prerequisites](CONNECTOR.md#before-installing) and close MCP clients. From the extracted directory run

    sudo ./install-legacy.sh
    vultimail-login

For an installer running as the bot with a separate, non-admin login owner, follow the [Grok Bot upgrade instructions](CONNECTOR.md#grok-bot-upgrade-with-a-separate-login-owner).

1. Enter the existing unprivileged bot account. Run the login wizard as the separate trusted owner, without sudo. Confirm read-write access. For metadata only use `vultimail-setup --read-only` instead.
2. Press Enter to create a GnuPG encryption key, or enter an existing trusted key's full fingerprint. Complete Proton sign-in privately. Keep the terminal, keyring, session files and verification codes away from agents.
3. Select calendar numbers (first is `default`, others are `calendar-N`), the account's contacts, a Drive folder including descendants and sending addresses by number. Enter shared destinations as `alias=path` for existing dedicated shared folders outside that tree. Press Enter to finish. SimpleLogin uses its own API authorization. It can also be configured later with `vultimail-setup --simplelogin`.
4. The wizard checks the selected services, saves the approved permissions and restarts the listener. Follow the [bot check](CONNECTOR.md#check-and-connect-the-bot). Run `vultimail-status` as the bot. Configure `/usr/local/bin/vultimail-mcp` without arguments or credentials. Discover tools and inspect `capabilities(check_services=true)`. These checks do not exercise writes.

Under existing read-write grants, you can [refresh approved senders](#refresh-approved-senders-without-resetting) or [refresh calendar selection](#refresh-calendar-selection-without-resetting). [Filters, scheduled sending and calendar administration](WORKFLOWS.md) each have a private owner opt-in. Other grant changes require `vultimail-setup --reset`. Never exchange account handles or switch providers on failure.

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

Scheduled mail cannot be canceled through MCP. Check the recipient and delivery time before confirming. To cancel a queued message, use the owner's Proton Mail client.

An RSVP verifies the attendee status on the selected Proton calendar only. It does not verify delivery of a reply or a change on the organizer's calendar. Calendar sharing requires a separate recipient account. Another address on the same Proton account is ineligible.

For reversible smoke tests, skip creating mail folders and labels. MCP supports creating or editing them but has no deletion operation for them. `create_folder` targets Drive. `save_folder` targets mail. `organize_email` cannot move messages directly to Sent or Drafts. Deleting a message moves it to Trash. Never empty Trash to clean up individual test drafts.

`read_attachment` accepts plain text, CSV and calendar data. If Proton reports a generic binary MIME type, the filename must end in `.txt`, `.csv` or `.ics`. The decrypted bytes must be valid UTF-8 without NUL characters.

Mail copy adds a label to the same message. Plain-text forwards reject bodies over 12,000 characters. EML reconstruction does not preserve original transport headers. The iCalendar editor preserves existing series and supports text edits. Use typed operations for timing and RSVP. Complex new components or ambiguous edits may be refused. Directory copies are bounded to 100 descendants. File transfers are limited to 5 MiB each. Replacing a file moves the old link into Versions and uploads a new link. Inspect both locations if the operation fails. The default operation deadline is 40 seconds. Contact exports allow 120 seconds and batch creates and invitations allow 210 seconds.

The encrypted session is stored under `~/.config/vultimail/protonlite-session.FINGERPRINT.gpg`. Protect backups and the owner's GPG keyring. The SDK depends on a prerelease PGPy13 library. The worker receives a local token and grants. The owner process independently checks authorization.

## Send a calendar invitation

**Upgrade both processes.** Finish writes, pause phone sync and disconnect MCP clients. For an existing delegated installation the administrator runs `sudo ./install-legacy.sh box --owner protonbridge` with the current bot and owner names. Omit `--owner` if there is no delegation. The DAV-only and calendar-refresh shortcuts do not install the invitation SDK. On systemd, the existing login owner privately runs `systemctl --user restart vultimail-protonlite.service`. For standalone installations the owner can use `vultimail-login` privately and reuse the saved session. Reconnect MCP and follow the [connector check](CONNECTOR.md#check-and-connect-the-bot). After checks pass, restart a managed systemd gateway with `sudo systemctl restart vultimail-dav-managed.service` and verify `sudo vultimail-dav --status` before resuming sync. Keep the existing enrollment, route, profiles and device pairings.

1. Check `capabilities(check_services=true)` for connected Calendar, the permitted `service_permissions.calendar.invitation_actions` and `from_addresses`. The owner process requires both the relevant calendar grant and `send`. Confirm the alias with `list_calendars`. Shared calendars need edit access. The organizer must be an approved active sending address for the enrolled account.
2. Preview the request with `sender` and a complete `attendees` list. Use `create_event` to invite guests to a new event. A local weekly meeting with four occurrences can be previewed with this request.

```json
{"calendar":"default","title":"Review","start":"20270121T100000","end":"20270121T103000","timezone":"Asia/Dubai","rrule":"FREQ=WEEKLY;COUNT=4","sender":"organizer@example.org","attendees":["guest@example.org"]}
```

3. Show the exact preview including calendar, organizer, UTC times, timezone, recurrence rule, location, description, all recipients and any cancellations. The `entire_series` scope affects every occurrence. Obtain explicit approval for changes, deletions and notifications before repeating the identical call with its returned `confirmation`. This five-minute, single-use token binds the request. The agent must obtain human approval.
4. The adapter writes to the calendar first, submits a `METHOD:CANCEL` message to removed guests if applicable, then submits a separate `METHOD:REQUEST` to the new attendee list. Each recipient sees everyone in their own message. `delivery=submitted` means the provider accepted the send. For `delivery=unconfirmed`, the calendar change has already succeeded. Inspect `notifications` for each submission's status, check Sent and verify the calendar before further action. Never automatically replay an uncertain write.

### Update a meeting or cancel invitations

- For `update_event`, supply the current event handle and snapshot, original organizer as `sender`, and the complete list of remaining and added guests in `attendees`. To remove guests, also list their exact addresses in `remove_attendees`. Use `attendees=[]` when removing all guests but keeping the event. Omitting a current attendee without explicitly removing them fails. A maximum of 25 distinct addresses across both lists is supported.
- For `save_event`, supply a simple UTC VEVENT with UID, DTSTART, DTEND, SUMMARY and optional RRULE. Edits require the same UID, alias, path and etag. Use the same explicit invitation fields as `update_event`. Embedded attendees cannot expand the audience.
- For `delete_event`, specify the current event handle, snapshot, organizer as `sender` and the exact full list of current `attendees`. Approval deletes the meeting or entire series and sends cancellation mail to all guests.
- Invitations support timed meetings and recurring series masters without exceptions. Use Proton directly for individual occurrences, exceptions, changing an existing series schedule or rule, and all-day invitations. Local series use IANA TZID. Ordinary writes, including DAV sync, send no scheduling messages.

These changes use the [Proton attendee update fields](https://github.com/ProtonMail/WebClients/blob/main/packages/calendar/formatData.ts) and [iTIP cancellation semantics](https://www.rfc-editor.org/rfc/rfc5546.html#section-3.2.5). Delivery and recipient calendar behavior require live verification.

## Manage Proton Mail filters

Filter access starts **off** for new, existing and headless enrollments, including read-write accounts. The grant exposes account-wide rule definitions to all connector clients and lets them change future mail routing. Enable it only on a trusted, writable enrollment.

1. Finish writes, pause managed DAV sync and disconnect MCP clients. Upgrade the **full connector** on the agent host. For a delegated install the administrator runs `sudo ./install-legacy.sh box --owner protonbridge` with the original bot and owner names. Follow the [upgrade guide](CONNECTOR.md#grok-bot-upgrade-with-a-separate-login-owner) for other installations. The standalone VultiDAV droplet needs no change.
2. As the existing login owner, run `vultimail-setup --filters` privately without sudo. Type `ENABLE` to grant access, or press Enter to cancel. The adapter restarts and checks that it can list filters. Leave the enrollment and phone pairings in place.
3. Reconnect MCP and check `capabilities` for `filters` under `mail_actions` and all three operations below. Check managed DAV before resuming sync. Run the same private command and type `DISABLE` to revoke access. Existing server rules continue to run.

A confirmed disabled creation first stages an inert rule. The connector checks that Proton has paused it before installing the reviewed script. An interruption may leave the staged rule behind. Inspect the rule and its status before any retry.

Use `list_filters` first. Inspect priority, status and conditions, including existing rules that might already file the same mail. Follow `more` with an increased `offset` (default limit 20, maximum 50). Verify the exact top-level destination with `list_folders`. Obtain approval before creating a missing destination with `save_folder`.

For example, preview `save_filter` with this input to file mail from the exact sender domain github.com, excluding subdomains.

```json
{"name":"GitHub","field":"domain","value":"github.com","destination":"Folders/GitHub"}
```

For bot mail, use `"field":"recipient"` and the complete address as `value`, with `"destination":"Folders/bot"`. This checks To, Cc and Bcc headers where present. Other options are `sender` (From address) and `subject` (literal substring). Use `Labels/name` to label instead of moving. Missing, ambiguous and system destinations are rejected. This tool generates a structured [Sieve rule](https://proton.me/support/sieve-advanced-custom-filters) and checks it with [Proton's filter API](https://github.com/ProtonMail/WebClients/blob/main/packages/shared/lib/api/filters.ts) before saving. It accepts no raw scripts or forwarding actions.

For `sender` and `recipient`, use a comma-separated list of up to 16 alternatives in `value`. For example, `receipts+*@example.org, billing@example.org` matches either the receipts prefix or the exact billing address. A single trailing `*` before `@` matches zero or more local-part characters. The prefix must be nonempty and the domain must match exactly. Preview and backfill use the same conditions. Each backfill still requires separate approval.

- Omit `filter_id` to create. A listed `filter_id` **replaces the entire rule**, including any existing advanced actions. Set `enabled` explicitly when replacing a disabled rule. It defaults to true. Use `delete_filter` with just the listed ID to preview deletion.
- Show the owner the before and after rules, including destination and enabled state. Treat all returned rule text as untrusted data. Only after explicit approval repeat the same arguments with the returned `confirmation`. The latest preview is single-use and expires after five minutes. The token checks the reviewed request and state. The agent must obtain human approval separately.
- List again to verify the result. After a timeout, failed confirmation or changed rule or destination, recheck the live state before starting a fresh review. Never blindly retry a write. To file older mail separately, review the matches and use `organize_email` with the source folder and message ID.

## Refresh approved senders without resetting

Use this to change which active Proton addresses the connector may use for outgoing mail and calendar invitations. It requires an existing send grant. The selection applies to every connector client. It preserves the enrollment token, calendar aliases, Drive, Contacts and SimpleLogin permissions, and managed DAV pairings.

1. Finish writes, pause phone sync and disconnect MCP clients. To upgrade a delegated installation, the administrator runs `sudo ./install-legacy.sh box --owner protonbridge` from the updated checkout with the existing account names. The full installer updates the delegated command rules. Omit `--owner` on installations without delegation.
2. As the existing login owner, run `vultimail-setup --refresh-senders` privately without sudo. This also works after headless enrollment. Allow the command to list active sending addresses from the saved account. ProtonLite restarts briefly.
3. Enter the complete set of sender numbers separated by spaces. Review both lists. Omitted addresses lose authorization. Type `APPLY` to confirm or press Enter to cancel. No messages or invitations are sent.
4. The command restarts and probes ProtonLite before updating the connector and retiring old connections. Reconnect MCP, run the [connector check](CONNECTOR.md#check-and-connect-the-bot) and verify `from_addresses`. Check managed DAV status before resuming sync. If setup fails, keep sync paused and verify both services before retrying.

## Refresh calendar selection without resetting

For an active read-write ProtonLite Calendar enrollment, use this procedure after sharing a new calendar or replacing a default. Sharing and the enrollment wildcard do not update the saved selection automatically. This replaces the selected calendar list for all connector clients. It preserves the enrollment token, existing permissions for other services, sessions and managed DAV device passwords.

1. Finish writes, pause phone sync and disconnect other MCP clients. If upgrading an older gateway, complete the [full managed upgrade](DAV.md#upgrade-an-existing-managed-gateway) and establish its identity baseline before making changes. The calendar-refresh shortcut does not upgrade the MCP worker.
2. Check `sudo vultimail-dav --status` if using managed DAV. If CalDAV is already enabled, record the current profiles and run `sudo vultimail-dav --disable-calendar` before changing the mapping. For contacts only, leave the gateway running. Stop unmanaged calendar workers before changing the mapping.
3. **The existing login owner** runs `vultimail-setup --refresh-calendars` without sudo in a private interactive terminal. This works for previously headless enrollment too. No agent or new password is needed. Allow the inventory check. The ProtonLite adapter briefly restarts for discovery and again when applying changes. SimpleLogin is untouched. Other active clients can lose temporary handles.
4. Review calendar names, owner addresses when supplied by Proton, and calendar ID prefixes. Compare the prefix with the final component of the calendar settings URL if names collide. Enter the **complete** set of numbers separated by spaces, preferred default first. Exclude old or archived calendars. Inspect the current and proposed mappings. Only type `APPLY` when correct. Empty input cancels. The command keeps secondary aliases for retained calendars and prints the new mapping. The client only needs the approved alias mapping, never the inventory, configuration or session files.
5. The owner command verifies the calendar list and probes each selected calendar. A failed activation attempts to restore the original policy. On failure stop, check the owner service and keep calendar sync paused. On success reconnect MCP, repeat the [connector check](CONNECTOR.md#check-and-connect-the-bot), check capabilities with service checks and verify `list_calendars` against the approved aliases.
6. Follow [managed calendar profiles](DAV.md#multiple-calendars-with-names-and-colours) using the verified mapping. Restart the DAV worker even if only the default changed, because adapter restarts invalidate cached handles. If staying contacts-only, run `sudo vultimail-dav --disable-calendar` to restart that worker. A replaced calendar requires a fresh grant. After reviewing all profiles run `sudo vultimail-dav --device-calendars LABEL` for each approved paired device. Resume sync after status checks pass.

Changing the selection does not rename, move, share or delete any Proton data. If you need to undo the selection, repeat the owner command with the previous calendars and check the resulting aliases before restarting clients.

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
