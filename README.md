# VultiMail

**Already enrolled?** [Connect SimpleLogin from Vulti](HEADLESS.md#add-simplelogin-to-an-existing-installation) without entering the API key in a terminal or signing in to Proton again.

Connect a local agent to Proton Mail, Calendar, Contacts and Drive through one owner session and one MCP command. SimpleLogin has a separate authorization in the same wizard.

[Set up reviewed Proton Mail filters](PROTONLITE.md#manage-proton-mail-filters) to file future mail in folders or apply labels. Filter access requires a separate owner opt-in.

See [reviewed workflows](WORKFLOWS.md) for rule backfills, mail threads, scheduled sending, calendar sharing and reversible contact cleanup.

## Linux MCP worker

Full Linux installations use the [Blood MCP worker](blood/README.md) by default. Download the release for your CPU architecture or build it from source with `blood/build-linux.sh` before installing. ProtonLite and SimpleLogin keep their existing owner services. Add `--python-worker` to a full install to select the Python worker instead.

See the [native coverage matrix](native/COVERAGE.md) for remaining gaps. The separate [Python-free staging package](native/README.md) includes the worker, [native Proton owner](proton/AUTHENTICATED.md), [Blood DAV gateway](dav-blood/README.md) and [SimpleLogin service](proton/aliases/README.md). It adds scoped drafts, sends, attachments, Drive file transfers, reviewed filters and standalone calendar writes. Tests use synthetic accounts. See the [Linux speed, memory and size measurements](benchmarks/NATIVE.md). The full installer keeps the Python services for workflows that still require them.

## Phone sync

For independent phone sync on a VPS, deploy [VultiDAV](VULTIDAV.md). One pinned Linux executable serves multiple Proton accounts with separate device grants and a shared concurrency limit. Use `vultimail` as the VPS service username and on every phone, with a unique password per pairing. The agent keeps using VultiMail. Configure a separate HTTPS host for [browser pairing](VULTIDAV.md#private-owner-setup) and optionally [invite family members by email](DAV-INVITES.md).

See [contact sync and duplicate review](SYNC.md), [encrypted snapshots and recovery](BACKUP.md), [sync health](DAV.md#sync-health-and-duplicate-uids) and [meeting invitations and cancellations](PROTONLITE.md#send-a-calendar-invitation).

The optional [CardDAV and CalDAV gateway](DAV.md) connects iPhone and DAVx⁵ to the complete Proton address book, including phone-only contacts, and selected calendars. See [Android contact import and upgrade](IMPORT.md). For [multiple calendars with names and colours](DAV.md#multiple-calendars-with-names-and-colours) or the default Proton calendar on a running gateway, follow the [managed CardDAV and CalDAV upgrade](DAV.md#managed-carddav-and-caldav). For [managed contacts-only sync](DAV.md#managed-contacts-only-setup), enable read-write Contacts during enrollment. Older connectors require a full upgrade for phone-only contacts. Then choose `sudo vultimail-setup --dav --funnel` for a public Tailscale HTTPS endpoint or `sudo vultimail-setup --dav --private --url https://dav.example.org` for your existing private proxy. Both issue a private five-minute pairing QR. Review the sync limits before enabling either option.

## Agent-triggered setup

For a bot with an existing Vulti MCP pairing and no owner terminal, use [headless setup](HEADLESS.md). **For SimpleLogin in the same one-shot enrollment**, use the [SimpleLogin profile](HEADLESS.md#one-shot-setup-with-simplelogin) before approval. The metadata-only example excludes aliases.

An owner can authorize Grok or another local bot to complete the first login using any [local credential helper](ENROLLMENT.md). The bot runs `vultimail-connect` with no arguments. The owner controls the account, helper, GPG key and service permissions.

## Interactive quick start

Use a trusted owner account with sudo and a separate unprivileged bot account on Ubuntu 22.04+ or Debian 12+. From the extracted directory run

    sudo ./install.sh
    vultimail-login

Enter the bot's Linux username when prompted. The owner privately sets up encrypted storage, signs in and chooses services. **The default wizard grants read-write access, including sending and deletion.** Use a dedicated test account. For metadata only, use `vultimail-setup --read-only` in place of the login command.

For SimpleLogin during interactive setup, answer `y` at `Set up SimpleLogin now? [y/N]` and enter the separate API key privately. Enter skips it. On an existing read-write installation the owner can run `vultimail-setup --simplelogin` and reconnect MCP clients.

Restart the bot to pick up group membership. Run `vultimail-status` as the bot, then configure its MCP command as `/usr/local/bin/vultimail-mcp` without arguments or credentials.

- [Grok Bot upgrade with a separate login owner](CONNECTOR.md#grok-bot-upgrade-with-a-separate-login-owner)
- [Install and check the connector](CONNECTOR.md)
- [Native operations, limitations and recovery](PROTONLITE.md)

The [provider interface](PROVIDERS.md) connects VultiMail to the bundled ProtonLite fork, which uses unofficial APIs. **Upgrading from Bridge requires a new private sign-in.** The installer archives the old configuration and access pauses until native login succeeds. Native operation requires the local owner service to be running.

## Optional custom domain

Domain ownership lets you move future delivery between providers. It cannot restore access to stored mail during an outage. The domain administration steps below are for the owner.

## Before switching

- Enable domain auto-renewal and set an independent renewal reminder. Keep a current payment method for both services.
- Protect Proton, DNS and registrar accounts with unique passwords and two-factor authentication. Use an independent recovery address that works if this domain stops receiving mail. Store recovery codes and the Proton recovery phrase offline in a secure location. Never put secrets or mail exports here.
- Record existing DNS settings, especially MX and SPF. List every address that receives mail and every service that sends for the domain. If migrating, keep the previous provider active and accessible.

## Connect the domain

1. Add the domain in a paid Proton Mail account. Publish the verification TXT record shown in Proton and verify it.
2. Create your address and any existing aliases before changing MX. Leave catch-all disabled unless needed.
3. Publish Proton's three DKIM CNAME records. Use a single SPF policy authorizing Proton and any legitimate senders still in use. Preserve existing DMARC enforcement. For a new policy, start with monitoring while checking senders, then move to quarantine or reject after verifying alignment.
4. Replace the old MX records with the exact priorities and hosts shown in Proton. Leave unrelated DNS records intact.
5. Run `bash check-mail.sh example.com` with your domain. Compare the results with Proton's setup screen. The script displays public records through the local resolver. A successful exit does not certify delivery.
6. From an independent mailbox, send a unique test to each address. Reply from Proton and inspect the received message headers for SPF, DKIM and DMARC passes and the correct From address. Check spam folders too.
7. If migrating, check both inboxes while DNS caches expire. Copy old messages and any late arrivals before closing the old account. If inbound delivery fails after switching, restore the saved MX records only if the old service still accepts those addresses. Check both inboxes again.

## Keep access during failures

- Weekly, export mail directly to encrypted storage using Proton's Export Tool. The files are decrypted. Keep a second encrypted copy offline. Weekly exports can leave up to a week of recent mail missing from the backup.
- Quarterly, open a sample exported EML and attachment offline, check recovery materials and repeat the send and reply test.
- During an outage, check [Proton status](https://status.proton.me/) and use your independent address for urgent communication. Avoid changing MX for a short interruption. A provider move requires working replacement mailboxes and verified DNS.

## Proton instructions

- [Custom domain setup](https://proton.me/support/custom-domain)
- [Recovery of encrypted data](https://proton.me/support/recover-encrypted-messages-files)
- [Mail export and restore](https://proton.me/support/proton-mail-export-tool)
