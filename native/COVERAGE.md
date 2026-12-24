# Native Linux coverage

The release archive is a staging build. The [MCP catalog](../blood/catalog.blood)
is shared with the installed worker. Discovery uses the worker configuration
and can advertise tools that the native backend does not implement. A
successful mock call tests a path through the software. Live Proton and
SimpleLogin interoperability still require validation.

| Area | Implemented in the native path | Limits |
| --- | --- | --- |
| Account | SRP enrollment, server proof, TOTP handling, account and address pins, refresh and protected session storage | No owner enrollment UI, CAPTCHA or hardware-key flow. GPG and real accounts untested |
| Inbox | Metadata, unread, paged search, arrival cursor, body search and read, attachment names | Body search scans up to ten per call. No thread assembly or complete MIME decoding |
| Filing | System folders, top-level folders and labels, counts, read status, flags, label copy, move and Trash | No folder creation, nested folders, bulk cleanup or permanent message deletion |
| Outgoing mail | [Drafts, scheduled sends, reply-all, forwards and attachments](../proton/transport/OUTGOING.md), including reconstructed EML | No byte-exact MIME forwarding. Recipient classification needs live validation |
| Contacts | MCP name and address index, CardDAV snapshots, conditional contact create, replace and delete | Narrow signed layout for edits. No full MCP contact workflow, groups, batch edits, merge or recovery |
| Calendar | Selected calendar summaries and CalDAV reads, UTC and all-day events, recurring series with exclusions | One pinned calendar, 31-day window, UTC event and series writes via CalDAV and MCP. No writes to meetings or individual occurrences, other time zones, overrides, RSVP or sharing |
| DAV | Loopback HTTP, per-device authorization, collection reports, ETags and incremental sync | Up to 128 resources and 1 MiB per collection. No automatic device provisioning or durable sync ledger |
| SimpleLogin | All 13 catalog operations through the separate [alias service](../proton/aliases/README.md) | Owner supplies configuration. No live provisioning tests |
| Drive | Rooted listing and search, download, new upload, copy, rename, create folder, recoverable file trash and [shared copies and version snapshots](../proton/transport/DRIVE.md) | 5 MiB file limit. No overwrite, move, provider revision changes, public links, ACL editing or directory edits beyond creation |
| Filters | List, create, replace, pause, resume, reorder, delete, match previews and separately reviewed backfills | Top-level destinations, bounded scans, one pending approval per owner |

## Where the permissions apply

The [owner policy](../proton/AUTHENTICATED.md) checks the caller, token,
account and permitted operation. Allowing the gateway to read contacts
does not enable MCP contact search. Allowing MCP contact search does not
authorize contact writes. CardDAV writes also require an appropriate
[device scope](../dav-blood/README.md#opt-in-contact-mutations). Deleting
a contact is permanent. Moving mail to Trash leaves it recoverable.

## Verification

Run `native/package-linux.sh` to exercise the Blood checks and build
the archive without installing anything. Run `tests/check_auth.sh` and
`tests/check_stack.sh` with the development dependencies for the
cross-process comparisons. See the [Linux report](../benchmarks/SUITE.md)
for the exact build order and synthetic benchmark design.
