# VultiMail private mail setup

Use [ProtonLite read-write mode](PROTONLITE.md) to test Mail, Calendar, Contacts and Drive with one owner session. Hybrid mode keeps all existing tools alongside ProtonLite. SimpleLogin has separate authorization.

For Mail, Calendar, Contacts, Drive and SimpleLogin through one MCP connection, use the [full suite installer and owner wizard](SUITE.md#full-suite-installation).

For the bot integration on Ubuntu, Debian or a Grok Bot computer, see the [VultiMail connector installation and verification guide](CONNECTOR.md).

For calendar, contacts, files, mail actions and email verification alerts, see [suite setup](SUITE.md).

Use one personal Proton mailbox with a custom domain you control. For agent access, use the [local CLI setup](CONNECTOR.md#connect-bridge). Only the owner signs in through the Bridge CLI. Agents must never use a Proton sign-in page. The domain administration steps below are for the owner. No computer at home needs to stay online. Proton controls live mail service. Domain ownership lets you move future delivery elsewhere, but does not give you access to stored mail during an outage.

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
