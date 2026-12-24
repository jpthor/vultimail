> **Legacy reference.** These instructions describe the [previous implementation](https://github.com/jpthor/vultimail/tree/1952659). The current branch uses the [native installer](native/README.md) and [private enrollment](proton/ENROLLMENT.md). Check [current coverage](native/COVERAGE.md) before using any workflow.

# Android contacts to Proton

This is a one-time copy from an Android Contacts vCard 2.1 export into the enrolled Proton address book. The importer creates contacts with and without email. It never requests an edit, merge or deletion. DAVx⁵ syncs its own account, so enabling it alone will not upload contacts from the device, Google or messaging accounts.

## Upgrade

1. Keep phone sync paused until the import verifies. Schedule a short connector outage. The administrator should record the existing DAV mode, origin and username before stopping a managed gateway with `sudo vultimail-dav --stop`. This removes the managed route and configuration. Device pairings persist for the same enrollment, origin, mode and username. Leave an unused gateway off.
2. Pull main with `git pull --ff-only origin main` from a clean main checkout. The administrator runs the **full** installer with the existing bot and login owner. For a delegated installation with bot `box` and owner `protonbridge`, the command is `sudo ./install-legacy.sh box --owner protonbridge`. Use the existing names and omit `--owner` for an installation without delegation. The DAV-only installer leaves the older owner service and MCP worker in place.
3. The login owner runs `vultimail-login` privately and reuses the saved session to restart the owner service with existing grants. No agent should perform the login. Reconnect MCP clients. As the enrolled bot, follow the [connector check](CONNECTOR.md#check-and-connect-the-bot) before import. Stop on failure and refer the owner to [ProtonLite setup](PROTONLITE.md).
4. The commands below use the previously provisioned managed DAV environment at `/opt/vultimail/dav-venv`. If it is absent, the bot can run `bash deploy/install-dav.sh` in the checkout and use `base="$HOME/.local/share/vultimail-dav"` and `python="$base/venv/bin/python"` instead. This separate virtual environment does not start a gateway.

## Import as the enrolled bot

Have the owner transfer the VCF privately to a directory accessible only to the bot. Keep it outside the repository. Set file mode 0600. Never include vCard contents, device passwords or pairing codes in chat or logs. Check the file against the owner's independent SHA-256 and card count. Run one importer at a time. Do not use a second import method for the same file.

Set these values for your source file and approved account in the same shell. The importer checks that the address is active on the connected Proton account. An active alias works even if it cannot send. Leave the sender allowlist unchanged. A DAV login label alone does not identify the destination.

```bash
base=/opt/vultimail
python="$base/dav-venv/bin/python"
file="$HOME/private/contacts.vcf"
address='user@example.org'
count=100
checksum='replace-with-the-owner-supplied-sha256'
import_android_contacts() {
    "$python" -I -B "$base/vultimail_import.py" "$file" \
        --account "$address" --expected "$count" --sha256 "$checksum" "$@"
}
```

Run the steps in order. Stop at any error. Only use the two apply steps for an authorized import.

```bash
import_android_contacts --offline &&
import_android_contacts &&
import_android_contacts --apply --limit 5 &&
import_android_contacts --apply &&
import_android_contacts
```

The offline step checks the digest, count and Android vCard conversion. The importer creates vCard 4.0 records with a product identifier, grouped email fields and embedded photo data URIs. It computes UIDs before this conversion. Preview checks tool discovery, Contacts availability, grants and the expected address through the normal local MCP relay. The pilot creates at most five missing contacts. The full run checks the inventory again, creates missing contacts in groups, then verifies every submitted UID and its content against a fresh inventory. Progress marked “Processed” is provisional until “Verified” appears. The final preview should report the expected number already verified and zero remaining. Report counts only. Keep the process in a private persistent shell.

The default group size is 100 contacts per MCP call. Following [Proton’s web importer](https://github.com/ProtonMail/WebClients/blob/main/packages/contacts/import/encryptAndSubmit.ts), the adapter submits up to ten concurrent requests of ten contacts each. It spaces groups according to request count. Large photos can reduce the group size. Use e.g. `--batch-size 20` on slower hosts. This setting controls throughput while `--limit 5` still caps the entire pilot at five contacts. Verification uses export pages with individual reads for missing records.

## Automatic recovery

The importer retries a rate-limited inventory read on the same page up to five times, retaining earlier pages. It waits for the longer of Proton’s Retry-After and exponential backoff. A malformed delay or a requested wait over five minutes stops automatic recovery.

After an import timeout or HTTP 429, the importer waits and scans the complete inventory. If all submitted contacts match, it continues. Otherwise it requires two consecutive scans showing the same missing UIDs before resubmitting only those contacts. It never resubmits an acknowledged subrequest. A late write can still arrive after both checks, so the importer verifies the full inventory at the end. A group gets up to three additional write attempts. The original pilot limit still applies.

A batch POST allows 10 seconds to connect and 45 seconds to read. The owner service allows 210 seconds for the whole group, the socket 215 seconds and the importer 235 seconds. “9/10 requests acknowledged” counts complete replies only. The tenth request may have saved some or all of its contacts.

Conflicting UIDs, incomplete inventories, authorization failures and exhausted retries stop the import. If it stops, have the owner check the connector and the last change, then repeat the preview with the original unchanged file. Never replay a numbered group or slice the source file. Stable UIDs allow a new run to recognize verified contacts. Contacts created elsewhere with different UIDs can still be duplicates. Share only sanitized diagnostics and counts.

After verification, the administrator can restore the [same managed DAV configuration](DAV.md#managed-contacts-only-setup) with `--no-pair`. Keep calendar sync and phone deletion disabled. Restore a public route only with explicit owner approval. Enabling the Proton address book on Android may display copies alongside existing contacts. Filter the display by account instead of deleting the original contacts.
