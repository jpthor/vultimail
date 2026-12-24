# VultiMail for Linux

This package includes the VultiMail MCP worker, the ProtonLite owner
(`vultimail-auth`), the DAV gateway, the optional SimpleLogin adapter,
the import and backup utility, the installer and systemd units. Each service keeps its own permissions.
The Blood relay and DAV pairing code renderer are built in. The Linux
executables include their third-party libraries. The host still supplies
glibc, GnuPG, CA certificates, time zone data and standard shell
tools. No Python runtime is needed. The default deployment uses systemd.
For an existing Python connector under tini, use the included Blood
supervisor and [container migration procedure](native/CONTAINER.md).

## First run

1. Verify the archive against a trusted digest before extracting. From the
   extracted directory, run `sha256sum -c SHA256SUMS` to check every file.
2. Read [installation and migration](native/README.md). Use the extracted
   archive instructions. The build commands in the technical guides are
   for a source checkout. The installer leaves services disabled.
3. The human owner reviews [permissions](proton/AUTHENTICATED.md) and
   completes [private enrollment](proton/ENROLLMENT.md). The administrator
   provisions the approved worker scope. Keep private inputs off the bot.
4. Follow [the connector check](CONNECTOR.md) using the
   [MCP client example](mcp.example.json). Check capabilities before
   using optional services.
5. For DAV, read [configured gateway](dav-blood/README.md#configured-gateway)
   and [owner commands](dav-blood/README.md#owner-commands). Use the installed
   executable `/opt/vultimail-native/libexec/vultimail-dav-blood` in place of
   the development binary `davpilot`. The systemd template expects JSON.
   The [standalone TOML example](dav-blood/deploy/example.toml) describes
   a separate launch mode. The [Caddy example](Caddyfile) only permits
   read requests on loopback. It cannot proxy pairing or writes.

## Beta test checklist

Use a disposable host and a dedicated test account. Keep the existing
deployment available until you have checked these workflows.

1. Start with the smallest permissions. Check MCP discovery and capabilities.
   Confirm that unapproved tools and folders stay unavailable.
2. Use disposable messages to check drafts, attachments and delivery to a
   second account you control. Check the receiving client for the expected
   sender, content and attachment.
3. Pair a test device with read access first. Check a test contact, an event
   spanning a time zone change and an edited occurrence of a recurring event.
   Enable writes only for the collections you intend to change.
4. Restart the services and check that sync resumes without duplicates.
   Revoke the test device and confirm it can no longer read the collection.

When reporting a problem, include the release tag, CPU architecture, OS and
sanitized steps to reproduce it. Omit credentials, device links, private
configuration, message bodies and contact or calendar data.

## Before cutover

Check [coverage and limitations](native/COVERAGE.md) and the
[workflow audit](native/AUDIT.md). Use the [owner candidate exporter](proton/ENROLLMENT.md#prepare-a-dav-device)
to pin a DAV device. See [additional permissions](native/README.md#review-an-access-change)
for SimpleLogin, sender approvals and filters.
Keep the existing service available for rollback. Live account and phone
interoperability remain unverified.

## Maintenance

- [Upgrade and rollback](native/UPGRADE.md)
- [Encrypted backups and selective restore](native/RECOVERY.md)
- [Resumable Android contact import](native/IMPORT.md)

## Service guides

- [Mail and filters](proton/transport/README.md) and [delivery](proton/transport/OUTGOING.md)
- [Calendar invitations](proton/transport/CALENDAR.md) and [DAV family invitations](proton/transport/FAMILY.md)
- [Drive sharing and versions](proton/transport/DRIVE.md)
- [SimpleLogin adapter](proton/aliases/README.md)
