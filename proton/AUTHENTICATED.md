# Staged authenticated Proton owner

The owner runs Blood for authorization, account binding, session refresh,
mail and contact operations and conversion to DAV records. Native dependencies include
Blood HTTP framing over OpenSSL, Proton's Go SRP and OpenPGP libraries, and GnuPG for local session
storage. The owner and gateway run without Python. The native installer leaves services disabled.
See [private enrollment and migration](ENROLLMENT.md).

## Offline validation

With Blood 0.0.22, Go 1.25 or newer, cgo, a C compiler and OpenSSL development
headers installed, run these commands from the repository root.

```sh
tests/build_native.sh
tests/check_auth.sh
```

The second script runs Blood verification, generated tests,
fuzz cases, release and AddressSanitizer tests and builds two executables.
Only `proton/build/vultimail-auth-mock` runs in integration tests. Its
transport and session encryption are replaced at build time. The same Blood
file locking and atomic publication code runs in both builds. The fixture supplies
ephemeral keys and a synthetic SRP peer. Never install the mock binary.
To compile the real executable alone, run `proton/transport/build.sh`.
See [transport](transport/README.md).

## Service boundary

The [user unit](deploy/vultimail-auth.service) describes the private owner
process. The installer rewrites the template to use `/opt/vultimail-native/libexec`, a dedicated
non-root account and an owner-controlled absolute `VULTIMAIL_AUTH_DIR`
with mode 0700. The directory holds a private `policy.json` (0600), an
exclusive lock and a GPG-encrypted session. The unit never enrolls an
account or automatically retries a failed login. The owner needs a working
`/usr/bin/gpg` and access to its own key. The installer does not activate the units.

| Policy field | Meaning |
| --- | --- |
| fingerprint | Full 40 or 64 hexadecimal digit GPG fingerprint |
| user_id, address | Expected Proton user ID and active address |
| token | Private IPC secret, 64 random hexadecimal characters |
| mail | Enable mail, defaulting to inbox metadata |
| folders | Allowed system folders, defaulting to INBOX |
| grants | Optional array of `content`, `organize`, `folders`, `draft`, `send`, `schedule`, `attachments`, `filters`, `empty_spam` and `empty_trash`. See [mail operations](transport/README.md#mail-operations) |
| senders | Exact approved addresses required for draft or send. Scheduling also requires `send` and host tzdata. See [delivery limits](transport/OUTGOING.md) |
| drive_root | Set to a safe relative folder path or explicitly allow the whole root with `/`. Omit to disable Drive |
| drive_grants | Subset of `tree`, `download`, `upload`, `file_edit`, `tree_write`, `shares`. Each of the last two requires all four base grants. Direct membership also requires `acl` and `shares` |
| drive_shares | Approved alias to dedicated folder map. See [Drive sharing and snapshots](transport/DRIVE.md) |
| calendar_write, calendar_delete | Independent DAV write and delete switches for the pinned calendar. Device authorization is also required |
| worker_event_create, worker_event_edit, worker_event_delete | Create and edit are independent. Delete also requires edit. The worker handoff sets `event_delete: false` for edit-only policies |
| blocked_senders | Array of blocked sender addresses or domains |
| contacts | Permit contact reads |
| calendar_id | Pinned default calendar ID, empty to disable |
| calendars | Up to 31 extra named pins mapping aliases such as `calendar-1` to distinct calendar IDs |
| worker_rsvp | Availability requires calendar access and approved senders. Responses also require event editing. Review the attendee and fresh `get_event` snapshot before `rsvp_event` |
| worker_calendar_admin | Reviewed calendar preferences and membership changes. Requires calendar access and event editing |
| contact_grants | Optional array of `contact_details`, `contact_create`, `contact_edit` and `groups` with both contact read switches enabled |
| worker_uid | Optional nonzero numeric UID for the separate worker |
| worker_contacts | Allow MCP email index queries when contacts are enabled |
| worker_calendar | Allow MCP summaries of the selected calendars |
| contact_write | Allow the DAV owner to create and replace supported signed contacts |
| contact_delete | Independently allow permanent DAV contact deletion |

By default the socket is `$VULTIMAIL_AUTH_DIR/socket` with mode 0600.
The [configured DAV gateway](../dav-blood/README.md) runs as the owner,
checks the socket peer and uses its own per-device permissions. It binds
to loopback. Keep the owner directory separate from the gateway configuration.

Specifying a different worker UID with mail enabled selects the shared
`/var/lib/vultimail-protonlite/adapter.sock` instead. The parent directory
must belong to the owner with mode 0711. An exclusive directory lock prevents two
owners from taking the same endpoint. A restart reclaims only a matching
recorded socket that explicitly refuses connections. Live or unfamiliar
sockets block startup. Dedicated family owners use separate private sockets. It checks the kernel peer UID and token. The
worker cannot invoke the private DAV write operations. Explicit record
permissions can expose vCards and iCalendar data through MCP. Explicit
mail grants may enable decryption and message changes. Set the worker's
discovery configuration to match the owner's authorized subset. This option conflicts with an
installed owner using that path. Do not point it at a running installation.

The [CardDAV write path](../dav-blood/README.md#opt-in-contact-mutations)
requires separate device and owner opt-ins. The editor accepts supported signed
layouts, including phone-only contacts. The owner checks signatures before editing
or deleting and makes a final source comparison before submitting. Updates
are not atomic with that check. Contact deletion is permanent. The example
Caddy configuration permits only reads. The [SimpleLogin service](aliases/README.md)
uses an independent socket and policy.

## Release limitations

The tests cover simulated login, server proof and second-factor decisions,
session rotation, account mismatches and encrypted records. Real Proton
interoperability, owner-side setup, GPG persistence and live service
operation remain unvalidated. Use the private CLI for enrollment.
Unsupported challenges stop enrollment. Calendar key signatures are checked.
Record rendering does not establish authenticity of every record signature.

The [coverage matrix](../native/COVERAGE.md) records test scope and limits.
For a raw solo `save_event`, supply the reviewed `calendar_identity` from
`list_calendars`. The owner rejects an unpinned raw write.
MCP supports reviewed meeting invitations. CalDAV writes remain separate
from email scheduling. Calendar identity pins and approved senders are
checked again when processing a confirmation. See [recurrence limits](../dav-blood/README.md). Migration requires owner confirmation of the private policy.
Keep the existing services for production until the necessary workflows
and deployment checks are covered.

## Removing a contact group

Use `list_contact_groups` to review the exact group and membership.
Only empty groups can be deleted. Changing membership requires a separate
review and approval using `save_contact_group`. Refresh the group listing
and any affected contact snapshots after membership changes.

After explicit approval, call `delete_resource` with `service` set to
`contact_group` and the current group `path` and `etag`. This requires
`groups`, `contact_edit` and the existing `delete_resource` permission
(`tree_write` and its prerequisites). The owner checks the current group
again and verifies removal. No member contacts are deleted by this action.
