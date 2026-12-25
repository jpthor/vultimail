# VultiMail

VultiMail connects a local MCP client to Proton Mail, Calendar, Contacts
and Drive. A separate service handles SimpleLogin. The native Linux
distribution includes the Blood worker, owner, DAV gateway and installer.
Blood also implements the MCP relay, import and backup tools, container
supervisor, HTTP transport and DAV pairing. The owner links a Go archive
for Proton's SRP and OpenPGP libraries and uses GnuPG to encrypt its session.
Blood manages TLS through statically linked OpenSSL. The suite builds and
runs without Python.

## Getting started

1. Follow the [Linux installation guide](native/README.md). Build as an
   unprivileged user with `./install.sh --build`. For a legacy systemd
   installation, read the migration procedure before installing.
   For an existing connector under tini, use the
   [container migration and rollback guide](native/CONTAINER.md).
2. The human login owner completes [private enrollment](proton/ENROLLMENT.md).
   Migration requires a fresh private login. It leaves the old session in place.
3. The administrator provisions the worker configuration and schedules
   the service cutover. [Connect the bot](CONNECTOR.md) using MCP stdio.

The installer leaves services disabled. Live interoperability remains
unverified. Review [coverage and limits](native/COVERAGE.md) before rollout.
The [workflow audit](native/AUDIT.md) tracks remaining setup and regression
gaps against historical phone, mailbox and recovery scenarios.
Use [CalDAV series editing](dav-blood/README.md) for detached occurrences
and [Drive access control](proton/transport/DRIVE.md#direct-access-control)
for reviewed membership changes.

## Development

Run `native/export-source.sh` in a Git checkout to create a source archive
from HEAD. The [CI workflow](.github/workflows/blood.yml) builds and tests
the archive on Linux ARM64 and x86-64. Never run installation tests on a
host containing real accounts.

The [legacy reference](https://github.com/jpthor/vultimail/tree/1952659)
preserves the previous Python application and comparison harness. This
branch includes a [native DAV gateway](dav-blood/README.md) with standalone
TOML configuration, browser approval and device pairing. The old installers,
Python maintenance tools and separate web application remain in the reference.
The [archived benchmark harness](https://github.com/jpthor/vultimail/blob/241f1c5/benchmarks/audit-linux.sh)
is available for reproducing historical comparisons. Current CI uses native builds only.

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
