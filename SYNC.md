> **Legacy reference.** These instructions describe the [previous implementation](https://github.com/jpthor/vultimail/tree/1952659). The current branch uses the [native installer](native/README.md) and [private enrollment](proton/ENROLLMENT.md). Check [current coverage](native/COVERAGE.md) before using any workflow.

# Contact sync and duplicate review

Save contacts in the VultiMail address book on iPhone or the DAVx⁵ account on Android. VultiMail passes phone numbers through as entered. It never infers a country or adds a dialing prefix. Previous region settings are ignored.

## Review the existing address book

First make an [encrypted snapshot](BACKUP.md). Pause competing syncs. After the [connector check](CONNECTOR.md#check-and-connect-the-bot), the enrolled bot can build a private review file using the active account address. The review uses the local MCP connector. It needs contact details access, and applying decisions needs contact editing permission.

```sh
umask 077
mkdir -p "$HOME/private"
review="$HOME/private/contacts.review.json"
cleanup_contacts() {
    /opt/vultimail/venv/bin/python -I -B /opt/vultimail/vultimail_cleanup.py "$@"
}
cleanup_contacts review "$review" --account owner@example.org
```

Read the file privately. It contains names, phone numbers and matching contact fields. Do not post it or its contents in chat. The command prints a SHA-256 digest and writes no contact data to Proton. Only unique UIDs are eligible. Telephone values must match exactly, including any country code, punctuation and extension. A shared phone number or email suggests a duplicate and does not establish identity. Generate a fresh review if upgrading from a previous version.

After explicit review, select the exact item IDs to apply. Replace the digest and IDs in this example. No option bulk-approves merges.

```sh
cleanup_contacts apply "$review" --account owner@example.org \
    --approve REVIEW_SHA256 --select 1,4
```

Each merge needs confirmation that both contacts are the same person. It copies distinct email, telephone, address and URL fields to the indicated target. The source remains intact. The tool refuses overlapping actions. Review again with a new filename after making changes. Every selected contact is reread before writing, with a snapshot check at submission. If any write fails, earlier writes may have succeeded. Stop and inspect the account before a new review.

## Incremental contact refresh

The gateway still inventories every contact ID to detect removals. If the server supplies a modification timestamp, an opaque revision hint allows the last complete in-memory scan to supply unchanged cards. A small number of changes triggers individual reads. Larger changes use batch exports. Absent timestamps, expired entries, provider restarts and failed writes trigger fresh reads. Cards are rechecked at least hourly during ongoing sync. Edits still require a fresh provider snapshot. No decrypted card cache is persisted on disk.

## Calendar identity

CalDAV learns the current identity of each alias on its first upgraded start. The owner service verifies this identity during each bound calendar call. Changing the default calendar cannot silently redirect a paired device to the replacement after that baseline. Review the profiles before running `sudo vultimail-dav --device-calendars LABEL` for each device that should receive all currently configured calendars. Other pairings keep their grants and device passwords.
