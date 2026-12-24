# Create-only Android contacts import

This is an owner-approved operation for the enrolled bot. Keep the source
in a private directory outside the checkout, owned by the importing user
with mode 0600 or 0400 and no extra hard links. Pause other contact changes
and run only one importer per account. Use an independent SHA-256 and count
provided by the owner. Never include private card contents in logs or chat.

The native utility uses the local MCP relay with no arguments or credentials.
[Check the connector](../CONNECTOR.md) first. The owner needs to approve
contact reads and the contact_details, contact_create and contact_edit
grants. Check the exact destination account with the owner. An active alias
does not have to be a sending address. No sender changes are needed.

## Validate and preview

Run in a private shell as the enrolled bot. Replace the example values first.

```sh
import_android_contacts() {
    /opt/vultimail-native/libexec/vultimail-tools import "$HOME/private/contacts.vcf" \
        --account owner@example.invalid --expected 2941 \
        --sha256 REPLACE_WITH_OWNER_SUPPLIED_DIGEST "$@"
}
import_android_contacts --offline
```

The offline check verifies the file digest and count and converts Android
vCard 2.1 to vCard 4.0. It retains the historical import UIDs, including
the ordinal of identical cards. UTF-8 quoted-printable fields, folded JPEG
photos, grouped email preferences and telephone values are supported.
Use the same unchanged file for every subsequent step. The source file and
the inventory are each limited to 64 MiB. Each converted card is limited
to 256 KiB. The connector must be able to issue handles for the collection.

After successful validation, run `import_android_contacts` with no flags.
This previews counts only. Inspect the count and account before any write.
The importer checks the active address, scans the complete contact index
and reads exported cards. It individually reads records omitted by bulk
export. A second index pass checks membership and available revisions.
Duplicate UIDs, conflicting field values or incomplete scans stop the run.

## Apply and recover

1. After explicit approval for a pilot, run
   `import_android_contacts --apply --limit 5`. This caps the entire run at
   five missing contacts. Review the final verification and the records.
2. Preview again. Obtain separate approval for the remaining contacts before
   running `import_android_contacts --apply`. Use `--batch-size 20` if needed.
   The default is 100 per MCP call with a 2 MiB encoded batch budget.
3. Wait for final readback. Run another preview and check that zero remain.
   Report counts only. Never infer permission to remove a duplicate or
   change an existing record.

Read throttles retry just the affected page up to five times. A transient
write timeout or bounded HTTP 429 triggers fresh inventories before any
retry. The importer requires two consecutive scans agreeing on missing
UIDs. Only missing cards in unconfirmed chunks can be sent again. A group
has at most three more attempts. A disappearing UID, changed account,
ambiguous response, invalid handle, or inaccessible connector stops recovery.
A late provider commit after both checks is still possible. The importer
verifies submitted IDs and content against the final inventory.

If a run stops, inspect the last change privately and check the connector.
Repeat the preview against the original file before deciding whether to
resume. Never replay a numbered batch or submit a sliced file. A contact
stored under a different UID will not be recognized as the same record.
