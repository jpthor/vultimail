# Native coverage and regression audit

The reference is [1952659](https://github.com/jpthor/vultimail/tree/1952659).
The [worker regression test](https://github.com/jpthor/vultimail/blob/a8c6253/blood/arguments.blood) checks all 104 visible
tools under a fully authorized synthetic policy. It hashes the ordered
discovery JSON including defaults, schemas and annotations. A route review
accounted for 82 direct operations, seven translated queries, 13 SimpleLogin
operations and two worker-local operations. These checks establish the
catalog and dispatch coverage. They cannot establish live provider behavior.

## What changed during the port

| Area | Earlier native behavior | Current behavior and limits |
| --- | --- | --- |
| [Mail](../proton/transport/README.md) | Basic paging and single-message filing | Header search, conversation assembly, Bcc redaction, folder and label creation and rename, reviewed Spam and Trash cleanup. Custom paths are top-level. Body search decrypts up to ten messages per call. |
| [Delivery](../proton/transport/OUTGOING.md) and filters | Draft, send and filter routes with limited workflow checks | Encrypted drafts, scheduled sends, replies, forwards, independent attachment grants, reviewed rule changes and backfills. Forwarded EML is reconstructed. Nested MIME handling is limited. |
| Contacts | Email index and individual DAV updates | Phone-only cards, groups, detailed reads, batch operations, merge with source preservation and recovery. Editing requires a supported signed layout. Permanent DAV deletion has a separate grant. |
| [Calendar](../proton/transport/CALENDAR.md) | Single calendar and UTC writes | Multiple pins, IANA zones, all-day edits, recurrence selectors, exclusions, up to 16 detached UTC overrides, availability, RSVP, invitations and sharing. Guest mail requires MCP approval. Local detached overrides, range overrides and arbitrary iCalendar properties remain unsupported. |
| [DAV](../dav-blood/README.md) | Small collections and volatile sync state | Durable sync history, scoped discovery, independent scans, conditional writes, device management, browser approval, optional QR pairing and [family invitations](../proton/transport/FAMILY.md). Up to 4,096 contacts and 4 MiB of cards. Each calendar covers up to 31 days, 128 events and 1 MiB. |
| [Drive](../proton/transport/DRIVE.md) | Basic files, folders, shared copies and snapshots | Adds replacement, moves and bounded tree operations with membership controls. Transfers are limited to 5 MiB per file and copies to 100 descendants. Versions use snapshots. Provider revision administration and public link creation are outside the MCP catalog. |
| [SimpleLogin](../proton/aliases/README.md) | Separate alias service | All 13 operations retain a separate socket and owner policy. Provisioning requires the owner. |

## Differences to check before switching

* [Private migration](../proton/ENROLLMENT.md) rotates the connector token
  and requires fresh owner authentication. Existing private sessions and
  device passwords are not imported. Re-pair devices. The owner can complete a CAPTCHA
  privately during native login. Hardware keys remain unsupported.
* The gateway accepts a documented TOML subset and binds to loopback.
  The administrator provides TLS and routing. The server returns retry
  delays on throttled or busy scans. The previous background scanner could
  serve older data while retrying internally. Writes are never replayed
  automatically.
* Legacy maintenance scripts and the full Python SDK are outside the
  discovery test. The native release contains no Python. Blood implements
  access policy, protocol handling, session persistence and DAV invitation
  storage. The owner links Go bindings for Proton cryptography. The suite
  uses OpenSSL, Blood bsqlite, GnuPG and system tools. See the
  [installation requirements](README.md).
* Real account login, encrypted persistence with the owner's GPG key,
  provider delivery and phone interoperability remain unverified. Keep
  the existing service available until the owner validates the required
  workflows and rollback path.

## Reproduce the checks

Run `tests/build_native.sh` and `tests/check_auth.sh` with synthetic
fixtures. The tests exercise the worker, mock-linked owner and loopback
gateway. They cover stale approvals, revoked scopes, provider readback,
incomplete inventories, conflicts, sync after restart and concurrent scans.
Use `native/export-source.sh` and run `./install.sh --build` in the extracted
Linux source tree for the release checks. They include Blood verification,
seeded and fuzz cases, AddressSanitizer, release tests, package checksums
and an isolated staging install. No live login is required.
