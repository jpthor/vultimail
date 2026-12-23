# Phone numbers and contact cleanup

## New and edited phone numbers

Save the contact in the **VultiMail address book** in Contacts on iPhone or the DAVx⁵ account on Android. A contact saved only to iCloud, Google or local device storage never reaches this gateway. Enter the number as usual. International format with the leading `+` is safest when a contact is from another country.

After the [full gateway upgrade](DAV.md#upgrade-an-existing-managed-gateway), the administrator can enable the Australia and UAE numbering plans for both phones. This setting is optional and applies to the existing gateway. No reset, pairing or device location access is involved.

```sh
sudo vultimail-dav --phone-regions AU AE
sudo vultimail-dav --health
```

The first command installs missing DAV dependencies if needed. The gateway reads the setting on each contact save. To disable future conversions, run `sudo vultimail-dav --phone-regions off`. Disabling leaves numbers already saved unchanged.

| Entered in Contacts | Sent to Proton |
| --- | --- |
| 0412 345 678 | +61412345678 |
| 04 234 5678 | +97142345678 |
| 050 123 4567 | +971501234567 |
| +44 20 7946 0123 | +44 20 7946 0123 |

Only new or changed telephone values are eligible. The gateway checks the configured numbering plans locally. It requires one valid fixed or mobile result whose national format matches the input digits. International numbers, short codes, ambiguous matches, conflicting address countries and unsupported formats stay unchanged. A match among the configured countries cannot establish the origin of every number worldwide. Include the country code for numbers outside the selected plans.

The gateway never requests phone location, time zone, SIM information or IP geolocation. Normalization happens at sync time. The canonical contact may appear on the phone after its next refresh. Check one test contact on both devices before wider use.

## Review the existing address book

First make an [encrypted snapshot](BACKUP.md). Pause competing syncs. After the [connector check](CONNECTOR.md#check-and-connect-the-bot), the enrolled bot can build a private review file, using the active address and chosen countries. The review uses the local MCP connector. It needs contact details access, and applying decisions needs contact editing permission.

```sh
umask 077
mkdir -p "$HOME/private"
review="$HOME/private/contacts.review.json"
cleanup_contacts() {
    /opt/vultimail/venv/bin/python -I -B /opt/vultimail/vultimail_cleanup.py "$@"
}
cleanup_contacts review "$review" --account owner@example.org --regions AU AE
```

Read the file privately. It contains names, phone numbers and matching contact fields. Do not post it or its contents in chat. The command prints a SHA-256 digest and writes no contact data to Proton. Only unique UIDs are eligible. Conflicting numbers are listed for manual review. A shared phone or email suggests a duplicate and does not establish identity.

After explicit review, select the exact item IDs to apply. Replace the digest and IDs in this example. To accept all reviewed number changes alone, use `--select phones`. No option bulk-approves merges.

```sh
cleanup_contacts apply "$review" --account owner@example.org \
    --approve REVIEW_SHA256 --select 1,4
```

Each merge needs confirmation that both contacts are the same person. It copies distinct email, telephone, address and URL fields to the indicated target. The source remains intact. The tool refuses overlapping actions. Review again with a new filename after making changes. Every selected contact is reread before writing, with a snapshot check at submission. If any write fails, earlier writes may have succeeded. Stop and inspect the account before a new review.

## Incremental contact refresh

The gateway still inventories every contact ID to detect removals. If the server supplies a modification timestamp, an opaque revision hint allows the last complete in-memory scan to supply unchanged cards. A small number of changes triggers individual reads. Larger changes use batch exports. Absent timestamps, expired entries, provider restarts and failed writes trigger fresh reads. Cards are rechecked at least hourly during ongoing sync. Edits still require a fresh provider snapshot. No decrypted card cache is persisted on disk.

## Calendar identity

CalDAV learns the current identity of each alias on its first upgraded start. The owner service verifies this identity during each bound calendar call. Changing the default calendar cannot silently redirect a paired device to the replacement after that baseline. Review the profiles before running `sudo vultimail-dav --device-calendars LABEL` for each device that should receive all currently configured calendars. Other pairings keep their grants and device passwords.
