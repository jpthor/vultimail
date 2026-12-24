# Encrypted snapshots and selective recovery

Use `/opt/vultimail-native/libexec/vultimail-tools backup` from an
authorized, unprivileged connector account. Only create and restore call the
local MCP relay. Key generation, inspection and extraction run offline.
The archive uses the legacy VultiMail backup 1 format, AES-256-GCM with a
fresh random nonce and the header authenticated as associated data. The
file limit is 256 MiB. Protect the key separately from the backups.

## Create a snapshot

Use a private working directory and a separate protected key location.
The following names and dates are examples. Have the owner confirm the
account, calendars and date window before capturing any content.

```sh
umask 077
tools=/opt/vultimail-native/libexec/vultimail-tools
"$tools" backup keygen /private/keys/backup.key
"$tools" backup create copy.vmb --key /private/keys/backup.key \
    --contacts --account owner@example.invalid --calendar default \
    --start 2026-01-01 --end 2027-01-01
"$tools" backup inspect copy.vmb --key /private/keys/backup.key
```

Generate the key once. The tool refuses to replace an existing key or
archive. Input keys and archives must be regular files belonging to the
caller with no group or other access. Symlinks and hard links are refused.
Repeat `--calendar ALIAS` for other selected calendars. Omit both contact
options for calendars alone, or omit all calendar and date options for
contacts alone. The end date is exclusive in UTC. The default starts
90 days before today and ends 365 days after today. Each calendar request
covers at most 31 days. The tool rechecks inventory and account bindings.
It cannot freeze remote changes during a scan.

Check service availability with the [connector](../CONNECTOR.md).
Contacts need `contact_details`, calendar records need `event_edit`.
Recovery also needs `contact_create` and `contact_edit` for contacts,
and `event_create` for calendars. Metadata-only access is insufficient.
An instance with missing permissions or an incomplete inventory stops.

## Review and recover

```sh
"$tools" backup extract copy.vmb --key /private/keys/backup.key --directory private-review
"$tools" backup restore copy.vmb --key /private/keys/backup.key \
    --contacts --account owner@example.invalid --only 1
```

Extraction creates a new private directory of numbered **plaintext** files.
Keep them private. Match the record numbers to the preview and the owner's
approved selection. Omit `--only` to preview all records in the chosen
collections or repeat it to select specific numbers. Calendar recovery
uses the original date window. Review events moved outside it separately.

Recovery is additive. Occupied and duplicate UIDs, meetings, alarms and
recurring events need private review. A changed account or remapped
calendar stops the operation. After explicit approval, repeat the exact
preview command with `--apply` and its digest. Changes to the archive,
selected inventory or proposed writes invalidate approval. Legacy previews
must be regenerated. A successful write must read back with the same UID.
If any step fails, inspect the last reported record before previewing
again. The tool never automatically repeats an uncertain write. A provider
may still change between the final scan and a write.
