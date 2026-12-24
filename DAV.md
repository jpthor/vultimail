> **Legacy reference.** These instructions describe the [previous implementation](https://github.com/jpthor/vultimail/tree/1952659). The current branch uses the [native installer](native/README.md) and [private enrollment](proton/ENROLLMENT.md). Check [current coverage](native/COVERAGE.md) before using any workflow.

# CardDAV and CalDAV for VultiMail

This optional Linux user service connects one ProtonLite account to iPhone and DAVx⁵. It is experimental. Only offline tests have run. Start with a test account or disposable records, keep backups, and leave your existing phone defaults in place until both directions work on both phones.

## What syncs

Phone numbers are saved as entered. See [duplicate review](SYNC.md).

- The whole selected Proton address book, including contacts without email. The gateway uses the contact inventory, checks exported cards against that inventory and reads missing records individually. Contact updates replace the whole vCard. Check custom fields and photos after edits.
- Existing Android contacts in other accounts stay where they are. To copy them into Proton first, follow the [Android import guide](IMPORT.md).
- Each selected calendar, from 90 days ago to 365 days ahead. Events outside the rolling window can disappear locally while remaining in Proton. Create a single event or one recurring series with a start and end and no attendees, exceptions or alarms. Edit its title, location, description or timed start and end. Use Proton for invitations, RSVP, changes to recurring events, alarms, floating times, and moving all-day events. Disable default alerts on the phone for test events. Complex events may be read-only or cause sync errors.
- The gateway loads each collection independently in memory at startup. Discovery works during loading. Requests that need collection data return HTTP 503 with `Retry-After: 30` until the first complete export is ready. If DAVx⁵ pauses, wait at least 30 seconds before retrying sync. Keep the existing pairing.
- After ten minutes, the next authenticated request starts another background scan. Phones can read the previous complete collection during refresh. Writes wait for fresh data and return 503 until then. Proton changes appear on the next sync after refresh. The gateway retains completed pages in memory and retries the affected index page, export page or individual contact up to five times for transient failures. It respects supported rate limit delays. An exhausted retry budget or inconsistent inventory triggers a fresh scan after backoff. Restarting the worker discards scan progress.
- Duplicate UIDs put only the colliding resources into [read-only quarantine](#sync-health-and-duplicate-uids). Incremental DAV tokens live in memory and clients may need to rescan after a restart.
- Phone writes go through the running connector. Edits require the last DAV ETag and use a provider snapshot. The provider cannot guarantee an atomic comparison and write. On a conflict, refresh the record and reconcile edits manually. A failed write affects that request. Check Proton before retrying an uncertain change. The gateway never replays it and requires a fresh snapshot before further writes to that collection when the outcome is unknown. Validation, conflict, rate limits and transient failures return 422, 409/412, 429 and 503 respectively, with Retry-After for transient errors. Failed scans automatically retry after 30, 60, 120 seconds and so on up to ten minutes while preserving prior data. Only fixed failure categories and retry timing are logged to Linux syslog. Never blindly repeat an uncertain write.
- Removal in Proton propagates to the phones. Phone-initiated deletion is disabled by default. The optional `--allow-delete` server flag authorizes paired devices to permanently delete individual contacts and eligible single events with an exact ETag. A client may issue many individual requests. Leave this off unless you accept that risk. Collection deletion is always blocked.

## Sync health and duplicate UIDs

On the managed host, run `sudo vultimail-dav --status` to check external discovery and `sudo vultimail-dav --health` to see the local dashboard. The latter uses the live worker even if the external HTTPS route is down. It doesn't initiate a sync or contact Proton.

Each row covers Contacts or one configured calendar. All times are UTC and start fresh when the worker restarts.

- **Last scan** shows when the gateway loaded the collection from Proton. During a contact scan, **Reading** identifies the current index or export page (starting at 1) or an individual lookup. A retry shows the next attempt time and a category such as `timeout`, `rate-limit`, `http-503` or `connector`. The worker omits contact identifiers and provider messages. The previous snapshot remains available.
- **REPORT** shows the last successful HTTP response to a DAV report. **Write** shows the last successful DAV write response. Neither confirms that a particular phone completed its sync.
- **Failed writes** counts distinct attempted resource names with unsuccessful responses. A successful write to the same resource clears its entry. The worker tracks up to 256 per collection, marks overflow and shows the five most recent HTTP failures.
- **Quarantine** counts all source records in colliding groups. For each group the gateway retains the previous DAV view, or selects a single deterministic read-only representation on cold start. Edits and deletes are blocked. Other resources keep syncing. No source is merged, rewritten or removed. Inspect the original records in Proton, verify identities and preserve a backup before resolving duplicates. Once the UID is unique, the next successful refresh restores normal sync.

The dashboard shows at most five conflict fingerprints per collection. Match a fingerprint locally using the first 12 hexadecimal characters of the SHA-256 digest of the DAV resource filename, including its extension. The bot writes only aggregate metadata and shortened fingerprints to a private `health.json` in the current state directory. No names, raw UIDs, contact or event bodies, credentials or device identifiers are saved in this file. There is no dashboard HTTP endpoint.

## Upgrade an existing managed gateway

Detailed contact read diagnostics and calendar identity checks require the current MCP worker and ProtonLite owner service. On installations that predate this feature, use the **full installer**. The `--dav-only` and `--calendar-refresh` shortcuts leave older components in place.

1. Finish active writes, pause phone sync and disconnect other MCP clients. Record the current profiles with `sudo vultimail-dav --status`. Confirm which calendars the existing devices should see before the first upgraded start. Keep the same enrollment and calendar mapping during the upgrade.
2. From the updated checkout, the administrator runs `sudo ./install-legacy.sh box --owner protonbridge`. Substitute the existing bot and login owner. Omit `--owner` for a non-delegated installation. Keep the existing route and device pairings. Avoid `--stop` and `--reset`.
3. On systemd, the existing login owner privately runs `systemctl --user restart vultimail-protonlite.service`. On a standalone host the owner can run `vultimail-login` privately and reuse the saved session. Reconnect MCP, follow the [connector check](CONNECTOR.md#check-and-connect-the-bot) and verify the configured aliases and their `identities` in `list_calendars` if CalDAV is enabled. Stop on a failed check.
4. The administrator runs `sudo systemctl restart vultimail-dav-managed.service` on systemd. For a running standalone gateway, use `sudo vultimail-dav --enable-calendar` to reload an existing CalDAV configuration or `sudo vultimail-dav --disable-calendar` to keep Contacts alone. Verify `sudo vultimail-dav --status` and `sudo vultimail-dav --health` before resuming sync.

The first successful identity lookup for each alias establishes the baseline for existing pairings. Earlier versions stored only aliases, so this baseline cannot detect a change made before that first lookup. After upgrading, review the [device grant instructions](#multiple-calendars-with-names-and-colours) whenever replacing a calendar.

## Managed CardDAV and CalDAV

Use a current ProtonLite connector. Follow the [connector check](CONNECTOR.md#check-and-connect-the-bot) first. Both Contacts and Calendar must be connected with contact_details, contact_create, contact_edit, event_create and event_edit grants. If unavailable, stop and have the owner review [private enrollment](PROTONLITE.md). Changing enrollment can require new pairings.

After [upgrading](#upgrade-an-existing-managed-gateway) the running managed gateway, the administrator can enable CalDAV.

```sh
sudo vultimail-dav --enable-calendar
sudo vultimail-dav --status
sudo vultimail-dav --health
```

This restarts the worker on the existing HTTPS route and checks discovery. Failed startup checks trigger an attempt to restore the previous configuration. Existing contacts-only credentials keep their original access. For a fresh install, add `--with-calendar --no-pair` to the chosen setup command below.

To keep an existing phone pairing, [update its calendar grant](#multiple-calendars-with-names-and-colours). For a new phone, pair privately using a new label. The password and QR are secrets. Never send them to a bot.

```sh
# iPhone, one device password for both accounts
sudo vultimail-dav --pair iphone-dual --with-calendar --password
# DAVx⁵, five-minute QR for both collections
sudo vultimail-dav --pair pixel-dual --with-calendar
```

On iPhone add a CalDAV account in Calendar settings and a CardDAV account in Contacts settings if needed. Use the displayed HTTPS server, username and device password for both. In DAVx⁵ select the calendar and address book. Avoid selecting Contacts twice if retaining a previous contacts-only account. Verify a simple timed event without alerts or attendees in both directions before choosing the new default calendar.

To return to contacts only, run `sudo vultimail-dav --disable-calendar`. Dual credentials regain calendar access if re-enabled with the same aliases and identities. Use `sudo vultimail-dav --revoke LABEL` to remove a credential permanently. Phone deletions remain disabled in managed mode.

### Multiple calendars with names and colours

The managed gateway serves one enrollment. Share a second calendar with that account in Proton and accept the invitation. Edit permission is required for writes. Proton sharing alone does not add the calendar to an existing enrollment. After checking capabilities and tool discovery, use `list_calendars` to confirm the selected aliases. Verify their ownership from the enrollment selection with the owner. The alias list alone cannot identify a calendar by name. The first selected calendar is `default`. Never assume the next is `calendar-2`. If a calendar is missing, use [owner calendar refresh](PROTONLITE.md#refresh-calendar-selection-without-resetting) to update the selection while retaining the existing gateway identity.

From a running, upgraded managed gateway, use one command in place of the plain enable command. These are example aliases and labels.

```sh
sudo vultimail-dav --enable-calendar \
  --calendar-profile default 273EB2 "Personal" \
  --calendar-profile calendar-7 8080FF "Shared"
sudo vultimail-dav --status
```

Each profile takes an enrolled alias, six hexadecimal RGB digits and a display name. Supply the full set including `default`. Startup checks the selected aliases and probes each with a read before serving. Status prints the configured mapping. Check the names, colours and event ownership on each client before writing. Each calendar has its own collection URL under `/vulti/ALIAS/`. CalDAV advertises the name and Apple calendar-color property with full opacity. Client overrides can take precedence. This changes no Proton metadata.

New `--with-calendar` credentials grant Contacts plus the configured calendars. Each grant is tied to both the alias and the calendar identity. If `default` or another alias points to a replacement calendar, existing devices lose access to that alias. Their Contacts and unchanged calendar grants remain active. After checking the replacement and all other served profiles, renew access only on the devices that should receive the entire set.

To extend a confirmed pairing to all currently configured calendars, verify the label and profiles, then run `sudo vultimail-dav --device-calendars pixel` as administrator. The device keeps its username, password and Contacts access. Pending QR tickets are ineligible. To remove calendar access while retaining Contacts, run `sudo vultimail-dav --device-contacts-only pixel`. Other devices are unaffected.

On DAVx⁵ allow Calendar access, open the existing account, refresh the CalDAV collections and select the desired calendars. Refresh collection discovery after changing a name or colour. Avoid enabling duplicate contacts or calendars on older accounts.

Running `--enable-calendar` without profiles retains the configured set. To serve only the default again, supply just its profile. Disabling Calendar clears the profiles and preserves device grants. Revoke obsolete devices before enabling their aliases again.

## Managed contacts-only setup

Use a private administrator terminal. These commands install a separate DAV environment and start one contacts-only gateway. Phones can read, create and edit contacts. Calendar sync and phone-initiated deletion stay disabled.

- **New installations** — Run `sudo ./install-legacy.sh box` with your bot username and complete [interactive](README.md#interactive-quick-start) or [headless](HEADLESS.md) enrollment with read-write Contacts enabled. The normal installer includes the DAV commands and leaves them inactive.
- **Already enrolled** — For phone-only contacts, [upgrade the connector and owner service](IMPORT.md#upgrade) before connecting the new gateway. The DAV-only installer cannot upgrade those components. When the connector already provides `list_contact_records`, `sudo ./install-legacy.sh box --dav-only` can refresh just the DAV tools. Stop any earlier manual worker before switching to managed pairing. Managed pairing state is separate and requires fresh pairing.

To update an existing managed systemd gateway with a current connector, run these commands from the new checkout. This keeps the device pairing and Funnel route intact. The `--stop` command removes the managed configuration and is unnecessary for this upgrade.

```sh
sudo ./install-legacy.sh box --dav-only
sudo systemctl restart vultimail-dav-managed.service
sudo vultimail-dav --status
```

Choose one of these commands, replacing the example username with your DAV login label. The default label for the first device is `pixel`. Add `--no-pair` to defer the QR.

```sh
sudo vultimail-setup --dav --funnel --username user@example.org
# Alternatively, with an existing private HTTPS reverse proxy
sudo vultimail-setup --dav --private --url https://dav.example.org --username user@example.org
```

**Funnel publishes the authenticated endpoint on the public internet.** The phone needs only DAVx⁵ and HTTPS. The host needs a Tailscale account, MagicDNS, HTTPS and permission to use Funnel. Setup installs Tailscale from its signed stable apt repository if needed. Follow the private Tailscale login and approval prompts. Use a dedicated node with no conflicting Serve or Funnel routes and a current Tailscale release supporting Unix sockets. The hostname appears in public certificate records. Setup uses the node's native HTTPS hostname without changing your DNS. The proxy targets a protected Unix socket so an unrelated process on port 5232 cannot be published.

**Private mode** uses your existing VPN and proxy to `127.0.0.1:5232` as described [below](#connect-privately). The host must resolve the HTTPS address and trust its certificate. Preserve the X-VultiMail-DAV response header for readiness checks. Both modes verify a matching gateway and 401 responses on the origin and both discovery paths before pairing. A failed check removes a newly created Funnel route when ownership can be confirmed. Check `sudo tailscale funnel status` after a failed or interrupted setup.

Keep the QR private. Open DAVx⁵ → + → QR code / connection profile, scan within five minutes, complete login within another five minutes and select **Proton Contacts** only. Never send the QR through chat. Use a unique device label per phone. Revoke a stale or expired label before reusing it.

```sh
sudo vultimail-dav --status
sudo vultimail-dav --pair pixel
sudo vultimail-dav --revoke pixel
sudo vultimail-dav --stop
```

The administrator supervises the listener. The enrolled bot runs the DAV worker and pairing operations. Systemd hosts start automatically after reboot. On standalone hosts, add `sudo vultimail-dav --start` to your host startup hook after the connector and owner service are ready. An exited worker restarts automatically. Use `--stop` to disable managed startup and remove the managed Funnel route. This leaves Tailscale installed and preserves pairings for the same enrollment, mode, origin and username. Revoke unwanted devices before stopping. Run setup again after stopping, or after changing enrollment.

A burst of 60 failed authentication or ticket attempts within a minute can temporarily throttle all devices. The gateway suppresses request logs. The proxy sees decrypted data. Use private mode if you cannot accept exposure to public requests.

## Manual gateway setup

The following steps cover the original private user service, including optional Calendar support. Do not run both services for the same deployment.



Use the existing unprivileged enrolled bot account. Do not run as root. Follow the [connector check](CONNECTOR.md#check-and-connect-the-bot) first. If it fails, stop and have the owner check the [private ProtonLite setup](PROTONLITE.md). Use `--contacts-only` for CardDAV alone. This requires connected Contacts with contact_details, contact_create and contact_edit. The default also requires Calendar with event_create and event_edit. It checks the actual MCP tool list and services before listening. It never needs the Proton password.

Manual calendar workers also need the current MCP and owner components. If an alias points to a different calendar, a manual worker refuses to start with the previous binding. Restore the original selection or provision a separate private state directory and fresh pairings for the replacement. Per-device grant renewal is available on the managed gateway.

From this checkout run

```sh
bash deploy/install-dav.sh
base="$HOME/.local/share/vultimail-dav"
dav() {
    "$base/venv/bin/python" -I -B "$base/vultimail_dav.py" --state "$HOME/.local/state/vultimail-dav" "$@"
}
```

For Contacts alone, run `dav --contacts-only` under the bot's supervisor. For a systemd user service, append `--contacts-only` to the installed unit's ExecStart line before starting. This limits all devices on that gateway. Leave it out if another device uses CalDAV. Reapply local unit edits after reinstalling.

```sh
systemctl --user daemon-reload
systemctl --user enable --now vultimail-dav.service
systemctl --user status vultimail-dav.service
```

Configure private HTTPS before pairing. The gateway accepts no logins until a device is enrolled.

Without a user systemd manager, run `dav` in the foreground under a private process supervisor. Use one instance only. The host, user service and owner connector must remain running. To include another authorized calendar, append `--calendar default --calendar calendar-2` to the server command, using only aliases confirmed by the owner. The first explicit flag replaces the default list. Never reuse a state directory or device passwords for another account.

To revoke a phone or cancel a pending QR, run `dav --revoke pixel` or `dav --revoke iphone`. This affects subsequent requests immediately. Revocation does not erase copies already on a phone.

## Connect privately

The service binds only to `127.0.0.1:5232`. Put a private HTTPS reverse proxy on the same host, reachable over your VPN. Use a dedicated hostname with a certificate both phones trust. Forward the entire origin including both well-known paths, DAV verbs, authorization and conditional headers. Disable access logs and body caching. Never expose the plaintext listener to the network.

For example, on a host already using Caddy, adapt this block with a private DNS name and the server's VPN address. Supply a trusted certificate through your existing TLS configuration. Restrict the listener to the VPN in your firewall.

```caddyfile
dav.example.org {
    bind 100.100.100.100
    reverse_proxy 127.0.0.1:5232
}
```

Basic authentication must travel over HTTPS. Each device has the same access to the selected collections. The gateway stores device password hashes, hashed UIDs and client resource filenames in its private state directory. Filenames can contain identifiers. Decrypted record bodies exist in process memory, in the HTTPS proxy and in the phones' native databases. Review backup settings and app permissions. The DAV endpoint offers no mail, Drive, or SimpleLogin operations.

## Pair the phones

### Pixel with a private one-time QR

Confirm your actual VPN HTTPS origin first. The hostname below is an example. Disable proxy request logging for `/pair/` and avoid terminal recording. On the enrolled host, run this command privately as the bot after defining the `dav` function above.

```sh
dav --pair pixel --url https://dav.thor.am/ --username jp@thor.am
```

This prints a private QR and steps. In [DAVx⁵ 4.5.22 or later](https://manual.davx5.com/integration.html), use the in-app connection profile scanner within five minutes. The first GET consumes the link and returns a fresh device password to DAVx⁵. Complete login within another five minutes. If scanning fails, revoke the label and issue a new QR. Treat the private QR as a password. Never paste it into chat, send it to an online QR generator or share a screenshot. Select **Proton Contacts** only. Keep using Proton Calendar separately.

### Manual login or shareable camera QR

```sh
dav --setup-qr --url https://dav.thor.am/ --username jp@thor.am
```

This prints a reusable username and server QR for a camera that opens davx5 links. It contains no credential and does not enroll a device. For manual pairing, run the appropriate command in a private terminal. Each prints a password once. Skip labels already paired by private QR.

```sh
dav --pair pixel --username jp@thor.am
dav --pair iphone --username jp@thor.am
```

Use your private HTTPS hostname, the chosen username and the corresponding device password. The username is a DAV login label. The host selects the Proton account. Legacy pairings retain username `vulti` and the internal principal URL stays `/vulti/`.

- **iPhone** — In Settings → Apps → Contacts → Contacts Accounts → Add Account → Other, add CardDAV. Under Apps → Calendar → Calendar Accounts, add CalDAV separately. Use SSL on port 443 for both. If discovery fails, try the principal URL `https://dav.example.org/vulti/`.
- **GrapheneOS** — In DAVx⁵ add an account using URL and username. Enter `https://dav.example.org/`, grant Contacts and Calendar access, select the address book and calendar, then sync. Use a calendar app that reads Android calendar storage. Allow DAVx⁵ background operation in the same profile.

For Contacts alone, skip the event checks. Verify a phone-only contact, a contact with email and a timed event created in Proton appear on both phones. Change the phone number on iPhone and move the event on Pixel. Check both edits in Proton and on the opposite phone. Repeat with new disposable records created on each phone. Check that no extra copies, lost fields, or shifted times appear before changing defaults. Existing iCloud or Google records stay in their original accounts.

## Offline tests

From the checkout after installing, run

```sh
~/.local/share/vultimail-dav/venv/bin/python -m unittest discover -s tests -p test_dav.py -v
```
