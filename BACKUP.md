> **Legacy reference.** These instructions describe the [previous implementation](https://github.com/jpthor/vultimail/tree/1952659). The current branch uses the [native installer](native/README.md) and [private enrollment](proton/ENROLLMENT.md). Check [current coverage](native/COVERAGE.md) before using any workflow.

# Encrypted contacts and calendar snapshots

Use this tool before a cleanup, migration or significant edit. Each file captures the vCards and iCalendar entries returned by the selected ProtonLite tools during a scan. You can extract any snapshot offline or recreate missing records in the same account. Existing records are never edited or deleted. Calendar recovery sends no invitations.

## Prepare once

Install the full connector and follow the [connector check](CONNECTOR.md#check-and-connect-the-bot). Run the commands as the existing unprivileged MCP client in a private terminal. No sudo, adapter commands or Proton credentials are needed.

The tool uses only the local MCP connection. Contacts require `contact_details` and an active account address. Calendar snapshots require `event_edit` to read complete events. For restoration, Contacts also require `contact_edit` and `contact_create`, and Calendar requires `event_create` and edit rights on each destination. The metadata-only enrollment cannot export records.

Set the paths for your account and private storage. Keep the key on separate protected storage. **Losing the key makes the snapshots unrecoverable.** Anyone with the key and archive can read the records.

```bash
umask 077
mkdir -p "$HOME/private/snapshots" "$HOME/private/keys"
key="$HOME/private/keys/contacts-calendar.key"
vultimail_backup() {
  /opt/vultimail/venv/bin/python -I -B /opt/vultimail/vultimail_backup.py "$@"
}
vultimail_backup keygen "$key"
```

The last command creates a new 256-bit AES key. Run it once. Existing key and archive paths are never overwritten. Key and archive files must belong to the current user and have no group or public permissions. Use trusted directories. Do not send the key or plaintext records to a bot or commit them to source control.

## Take a snapshot

Finish edits and pause competing syncs. Verify active aliases with MCP `list_calendars` and substitute your address and calendar aliases below. Omit `--contacts --account …` for calendars only. Omit all `--calendar` flags for contacts only.

```bash
file="$HOME/private/snapshots/$(date -u +%Y%m%dT%H%M%SZ).vmb"
vultimail_backup create "$file" --key "$key" \
  --contacts --account owner@example.org \
  --calendar default --calendar calendar-2
vultimail_backup inspect "$file" --key "$key"
```

Check the reported dates and counts. Calendar coverage defaults to 90 days before today through the start of the day 365 days ahead, in UTC. To choose a different interval, add both `--start 2025-01-01 --end 2028-01-01`. The end date is exclusive. Events are collected from the provider's listings in windows of up to 31 days. Recurrences with the same record handle are archived once. Phone-only contacts are included even when the email export omits them.

A snapshot is an application-level export, bounded by the reported start and finish times. The tool checks the inventory twice to catch membership changes. Proton does not provide an atomic snapshot across these calls. Concurrent content edits can still be captured at different instants. Provider sharing settings, group assignments, credentials and device pairings are outside the archive. The AES-GCM archive is assembled in memory with a 256 MiB file limit. Split large calendar ranges into separate files if necessary. Schedule the create command with a fresh filename for each retained recovery point. No scheduled jobs or retention cleanup are installed automatically.

## Review and recover

Choose a known-good archive. These two commands are offline. Extraction writes **plaintext** files into a new private directory using numeric IDs and collection names. Protect the directory and treat its contents as untrusted data.

```bash
vultimail_backup inspect "$file" --key "$key"
vultimail_backup extract "$file" --key "$key" --directory "$HOME/private/review"
```

Pause writers. Recheck the account, destination calendars and their current sharing audiences. Preview only the collections you want to restore.

```bash
vultimail_backup restore "$file" --key "$key" \
  --contacts --account owner@example.org --calendar default
```

The preview reports missing record numbers and skipped counts. Match the numbers to the extracted files. To recover only particular entries, add one or more `--only NUMBER` options and preview again. A remapped alias or different account blocks recovery. The tool compares UIDs within each selected collection and the archived date range. It skips duplicate UIDs, unchanged records and newer or otherwise different versions. Review any records moved outside that range manually. Entries with attendees, scheduling methods, alarms, recurrence rules or exceptions require manual recovery. The provider can also reject unsupported fields or an organizer that does not match the selected calendar.

After reviewing and approving the exact records, repeat the same command with `--apply` and the printed SHA-256 value. Any change to the archive, selected inventory or proposed list requires another preview. The digest detects plan changes. The owner controls approval in the private terminal.

Updates are additive and run one record at a time. The tool verifies each returned UID. It leaves all existing records intact and cannot undo later edits in place. Use the extracted files to review historical versions of edited records. Provider formatting can change during a round trip. Inspect restored records before resuming sync.

On any failure, stop and check the last reported record in Proton before taking further action. An interrupted upload may have succeeded. Earlier successful writes remain in place. Verify the connector, inventory and sharing permissions, then preview again. No failed write is automatically replayed.
