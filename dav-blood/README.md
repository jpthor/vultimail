# Blood DAV gateway

The native server runs without Python on IPv4 loopback. Its two launch modes
are mutually exclusive. Configured mode reads records through an authenticated
owner socket. Synthetic mode serves in-memory fixtures. Only synthetic records
have been tested.

## Build and run the synthetic mode

With Blood 0.0.22 on PATH, from the repository root run

```sh
(cd dav-blood && blood check && blood test --release && blood test --asan && blood test --seeds 2000 && blood build --release -o davpilot)
VULTIDAV_BLOOD_BIN="$PWD/dav-blood/davpilot" go test -count=1 dav-blood/gateway_test.go
VULTIDAV_SYNTHETIC=1 dav-blood/davpilot
```

The first stdout line is the chosen TCP port. Connect to 127.0.0.1 over HTTP.
Basic authentication uses the public username `vulti` and a public fixture
password from this table. Never use real credentials or personal data.
The principal is `/vulti/`. Stop with Ctrl-C. The server also exits after
1,024 connections and discards its in-memory store.

| Collection | Read fixture | Writable fixture |
| --- | --- | --- |
| /vulti/contacts/ | fixture-contacts | fixture-write-contacts |
| /vulti/default/ | fixture-calendar | fixture-write-calendar |
| Both | fixture-all | fixture-write |

## Synthetic owner snapshot

The optional startup snapshot reads the same synthetic records from the
Blood owner socket. Set `VULTIDAV_OWNER_FIXTURE_DIR` on the DAV process to
the fixture owner's `VULTIMAIL_OWNER_FIXTURE_DIR`. Use a fresh
`/tmp/vultidav-XXXXXX` directory with mode 0700. The owner must run in
`VULTIMAIL_OWNER_FIXTURE_SCOPE=full` mode. The server checks directory
and socket type, owner UID, permissions and Unix peer identity. It verifies
the fixed account and calendar pins, resolves the two opaque resource handles
through the fixture protocol and checks each body and digest against the
known synthetic records. Any discrepancy aborts startup before listening.
All scopes are read-only in this mode. No HTTP input reaches the socket.

## Configured gateway

A private launcher sets `VULTIDAV_CONFIG_DIR` to an absolute directory
owned by the DAV process user with mode 0700. Keep all parent directories
trusted. The server opens `config.json` relative to that directory, rejects
symlinks and checks that the file is regular, owner-only (0400 or 0600), has
one link and contains at most 64 KiB. No secrets belong on command lines.
The directory and file must be supplied by the owner. The gateway neither
performs login nor opens account session files. It runs until stopped and
announces its loopback port on stdout. A supervised TLS endpoint with
authentication rate limits is needed before allowing outside clients.
The gateway throttles all devices for the remainder of a minute-long
window after 60 failed credential attempts. Empty challenges do not count.

The configuration has nine required fields and an optional `calendars` array.

| JSON field | Owner-supplied value |
| --- | --- |
| `socket` | Absolute path to the trusted owner socket |
| `uid` | Nonzero numeric UID expected from the Unix peer |
| `token` | 64-character private owner IPC token |
| `address` | Account address for contact account checks |
| `account_identity` | Pinned account fingerprint, 64 lowercase hexadecimal digits |
| `calendar_identity` | Pinned default calendar fingerprint in the same format |
| `start`, `end` | Increasing UTC timestamps in YYYYMMDDThhmmssZ form within the owner's supported calendar window, at most 31 days |
| `devices` | Up to 128 unique records containing `authorization_sha256` and `scope` |

### Multiple calendars

The original nine-field configuration remains valid. To mount additional
owner-approved calendars, add an optional `calendars` array of at most 32
entries. Each entry has a canonical alias (`default`, `calendar-1`,
`calendar-2` and so on), the unique owner-issued calendar identity,
a display title and a six-digit RGB color. A `default` entry customizes
the original calendar and must match `calendar_identity`. For example,
replace the identity placeholder with the verified 64-digit pin.

```json
{"alias":"calendar-2","identity":"REPLACE_WITH_VERIFIED_PIN","title":"Work","color":"417BC6"}
```

Add `calendar_identities` to a calendar-enabled device to specify its
nonempty list of allowed pins. Include the default pin explicitly to
keep access to it. A device without this field retains only its original
default calendar access. Contacts-only devices cannot select calendars.
The gateway filters principal discovery, checks visibility before socket
access, sends the selected identity for each operation and checks the
alias-to-identity mapping before and after inventory. Multiget and sync
tokens never span collections. Changes to device grants take effect on
the next request. Changing mounts requires a restart.

Each device entry holds the lowercase hexadecimal SHA-256 of the exact
HTTP Authorization value, including the `Basic ` prefix. Use a unique
high-entropy device secret (32 random bytes encoded as base64url or longer).
No public fixture credentials are accepted in this mode. The scopes
`contacts`, `calendar` and `all` are read-only. Four additional scopes
allow contact or calendar mutations as described below. Atomically replace the file to update or
revoke devices. An empty list disables all access. Changing owner or window
settings requires a restart. See the synthetic configuration in
[the HTTP tests](https://github.com/jpthor/vultimail/blob/a8c6253/proton/crypto/calendar_override_test.go) for a complete example.

Each authorized collection request checks only its own collection.
The gateway checks the peer UID before sending a token and checks the
device configuration again before returning records. The authenticated
owner accepts an expected account pin and address and returns the contact
snapshot with its pin in one socket round trip. Calendar scans and older
fixture owners use separate pin checks before and after the scan.
The gateway bounds a complete scan to 30 seconds. The native owner supports
up to 4,096 contacts and 4 MiB of card bodies within the 8 MiB encoded
response limit. Each calendar is limited to 128 events and 1 MiB of bodies.
A complete contact index defines membership. Bulk exports provide the cards,
and individual reads recover omitted records such as phone-only contacts.
A duplicate UID is read-only until resolved. The gateway prefers the
previous representation when it remains present in the current scan. Unsupported or incomplete scans
fail with 503. Failed scans never serve old data. Device-visible names
default to UID hashes.

For repeated CardDAV `addressbook-query` reports, the gateway keeps one
successful response of at most 4 MiB in memory per account. Reuse requires
the same device, permissions, configuration, depth, query bytes and sync
checkpoint. The gateway checks the owner over the private socket on every
request. The owner can confirm the previous inventory for at most five
seconds from the start of the scan. Hits never extend that deadline.
An external contact edit may take that long to appear in a repeated query.
Local contact mutations, a new scan, account changes and failed scans
invalidate reuse. The gateway never writes response bodies to disk.
An expired response can remain allocated while the gateway is idle.

The configuration directory must be writable. Only one gateway can hold
`sync.lock`. Private, atomically replaced `sync-*.json` files (up to 4 MiB
each) keep resource paths, UID hashes, ETags and 32 recent collection
revisions across restarts. A journal exceeding 8,192 changes resets the
sync token to force a full sync. Private `health.json` records the current
process marker, scan status, conflicts and recent write error codes.
It omits record contents and stores only hashed resource identifiers. Treat these files as sensitive. Client filenames
may reveal personal data. An invalid checkpoint blocks its collection.
Restore a trusted backup while the gateway is stopped. Removing a checkpoint
resets the collection's sync history and client filename mappings.

Clients may create up to 1,024 custom UID-to-filename mappings per collection.
Use ASCII letters, digits, dots, underscores and hyphens, at most 255 bytes
including the extension. A leading dot is forbidden. A 64-digit lowercase
hexadecimal stem is reserved for the matching SHA-256 of the unfolded UID.
Mappings survive deletion to prevent filename reuse by a different UID.

### Owner commands

First follow [private DAV preparation](../proton/ENROLLMENT.md#prepare-a-dav-device).
The owner exports `candidate.json` with `--dav-candidate` while its
service is stopped. Start that service before enrolling the gateway.

Run the installed `vultimail-dav-blood` as the gateway owner with
`VULTIDAV_CONFIG_DIR` set. In the source build the executable is `davpilot`.
The following commands use the native JSON configuration above.

- `enroll` installs a private `candidate.json` as the initial `config.json`.
  It requires an already enrolled native owner, an empty devices array
  and matching contact, account and calendar pins. It refuses to replace
  existing configuration. Use `enroll --contacts-only` for a plan with
  an empty calendar list.
- `check` validates the private configuration offline. `serve` runs the
  configured gateway. Omitting the command still starts the gateway.
- `pair phone https://dav.example.invalid` adds a unique device with
  read-only contacts access and prints its credentials once to the owner's
  controlling terminal. Use `--qr` for a five-minute DAVx⁵ setup URI.
  Keep both the URI and password private.
- `--scope` accepts one of the documented scopes. `--contacts-only` selects
  contacts. Repeat `--calendar ALIAS` to choose exact mounted calendars.
  Selecting aliases without a scope enables read-only contacts and those
  calendars. Calendar-enabled scopes without aliases use the default only.
- `devices` lists labels and scopes. `revoke phone` removes the exact
  labelled grant for subsequent requests. Use 1–48 lowercase letters,
  digits, hyphens or underscores starting with a letter. Existing unlabelled
  grants remain valid. Assign each a unique `label` in the configuration
  before revoking by name. Revoke and pair again if credential display fails.

The native command also accepts these management flags.

- `--status` reports the local worker lock and device count. `--health`
  returns bounded per-collection counts, phases and timestamps from the
  current instance, including retry timestamps. A restart invalidates the old report until the next
  collection scan. `--report-health MARKER` also checks the supplied
  `X-VultiMail-DAV` instance marker.
- `--pair LABEL --url HTTPS_ORIGIN` selects QR pairing. Use `--password`
  for direct credentials, `--username NAME` for a custom Basic username,
  or `--with-calendar` for the configured calendars. A matching
  `browser.json` can supply the DAV origin when `--url` is omitted.
- `--device-calendars LABEL` grants the currently mounted calendar pins
  to a named read-only device. Confirm the intended device and each
  calendar first. `--device-contacts-only LABEL` removes calendar
  access from a read-only contact device. Both preserve the credential
  and refuse to change write grants. `--revoke LABEL` removes the grant.

### Standalone family server

The same binary also accepts the standalone TOML layout. Leave
`VULTIDAV_CONFIG_DIR`, `VULTIDAV_PORT` and fixture variables unset.
Use an absolute TOML path owned by a trusted account with group and
other writes disabled. Use a private state root with mode 0700.
A [sample configuration](deploy/example.toml) shows two accounts.

```sh
vultimail-dav-blood --config /etc/vultidav/config.toml check
vultimail-dav-blood --config /etc/vultidav/config.toml --state /var/lib/vultidav enroll alex
vultimail-dav-blood --config /etc/vultidav/config.toml --state /var/lib/vultidav pair alex phone --qr
vultimail-dav-blood --config /etc/vultidav/config.toml --state /var/lib/vultidav serve
```

The parser accepts the documented top-level keys, `[users.LABEL]` tables,
inline calendar arrays and the optional `[invitations]` table. Other TOML
syntax can fail validation. Use 1–16 users, up to eight named calendars
per user and distinct lowercase HTTPS origins for DAV and browser setup.
`check` validates the TOML offline. It does not establish that any account
is enrolled. With no matching enrolled accounts, `serve` exits with status 3
and neither the DAV listener nor the browser setup site starts. Keep the
existing service running until native enrollment is complete. Verify the
new server on a separate loopback port before switching the proxy.

Each user needs a separate 0700 subdirectory of the state root, named by
their label. If a user already has a native MCP owner on this host, the
gateway can reuse that account's existing session under the same login UID.
Follow [Prepare a DAV device](../proton/ENROLLMENT.md#prepare-a-dav-device)
with the existing owner and the new label directory as `VULTIDAV_CONFIG_DIR`.
Stop the shared owner for candidate generation and restart it in normal
shared mode before enrollment. This interrupts MCP briefly. No second
login or dedicated unit is needed for that account. The gateway runs with
the owner's local privileges in this arrangement. Use it only within the
same trust boundary. Never copy a session or grant another user access
to the owner's socket.

For other accounts use [dedicated DAV-only owners](../proton/ENROLLMENT.md#dedicated-dav-only-owners-for-a-family).
Export each owner's pinned `candidate.json` into its gateway state directory and run
`enroll LABEL`. The exact address, titles, colors and alias order must match
the TOML. The first calendar uses `default`, followed by `calendar-2` and
so on. The gateway does not import old plaintext account sessions or device
passwords. Re-enroll through the native owner and pair each phone again.
Check which contacts and calendars the owner approved before pairing.

`pair LABEL DEVICE` uses the TOML origin and read-only access to contacts
and all declared calendars. Add `--contacts-only` or `--qr` as needed.
Use `devices LABEL` to review labels and `revoke LABEL DEVICE` to remove
a grant. For browser setup, install a matching `browser.json` for each
participating user and run `approve LABEL`. Restart after changing the
tenant list or pin configuration. Device-only changes are reloaded.
The gateway skips unavailable configurations on startup and refuses
ambiguous credentials, duplicate account identities and unknown hosts.
Preserve the original host through the TLS proxy.

`max_parallel` is an upper bound, not a guarantee of simultaneous requests.
For contacts-only entries, enrollment checks the address and account
identity without accessing the calendar service. A native configuration
still needs its separate 64-digit calendar pin field. Leave the
`calendars` array empty and issue only contacts grants for these entries.

For opt-in [family invitations](../proton/transport/FAMILY.md), declare the
approved sender and exact public verification key under `[invitations]`.
Run `export-invitations 5241` with the same `--config` and `--state`
options to create `family.json` in the state root. Choose an unused
receiver port distinct from the gateway port. The command refuses to
replace an existing policy. Run the registration receiver separately
with that state root as `VULTIDAV_FAMILY_DIR`. After verifying a new
pending label, the administrator must add its matching user declaration,
provision its private native owner configuration and restart the gateway.

### Private browser approval

The gateway owner can opt into browser pairing by adding a 0600
`browser.json` next to `config.json`. Choose two distinct lowercase HTTPS
origins. An invalid browser configuration disables request handling.
Example values are placeholders.

```json
{"auth":"https://setup.example.invalid","dav":"https://dav.example.invalid"}
```

Route both sites through a trusted TLS proxy to the same gateway. Preserve
Host and Origin. On the setup site publish only GET `/`, GET `/setup`,
POST `/begin` and POST `/device`. If using [family invitations](../proton/transport/FAMILY.md),
route POST `/family/join` separately to the registration receiver. Keep
headers, body data, query strings and ticket paths out of logs. Apply rate
limits. Keep the gateway bound to loopback. The four setup endpoints
share a separate 60-request limit per minute, independent of DAV authentication.

1. Open the trusted setup site in a private browser. Start setup and leave
   the browser open. The site never asks for a Proton password.
2. As the gateway owner, run `vultimail-dav-blood approve` privately. Check
   the account and host, then enter the reference shown in **your own**
   browser. Never use a reference supplied by someone else.
3. Return to the same browser and check approval. Within 15 minutes, choose
   a unique device label and optional calendars. Each approval authorizes
   one read-only device. Connect within five minutes. An interrupted setup
   may require revoking the device and obtaining another approval.

The gateway renders Android setup codes and terminal QR codes for
`pair --qr` directly in Blood. No helper process receives the ticket.
Treat the code and its DAVx⁵ URI as private until they expire.

### One-time DAVx⁵ setup

An owner-only launcher can run `VULTIDAV_ISSUE_TICKET=1 davpilot` separately
from the server and capture its private JSON output. The result contains
`ticket`, `ticket_sha256` and `expires` (Unix seconds). Never log this
output or pairing URLs. Add the hash and expiry to a device entry in
place of `authorization_sha256`, together with a `username` (1–48 ASCII
letters, digits, hyphens or underscores), an HTTPS `origin` without a
trailing slash, the approved `scope` and any applicable calendar pins.

Within five minutes, the device may redeem `/pair/<ticket>.json` once
with GET. Its DAVx⁵ profile contains a fresh password. First authenticated
use must follow within five minutes of redemption. Keep the device entry
including the original expiry for continued use. Delete it to revoke access
and generate a new ticket to re-pair. Preserve the private `device-*.json`
files alongside the configuration to prevent replay across restarts.
An interruption after redemption may require revoking the grant and
repeating pairing. Only exercise this flow on a trusted test setup.

On a full snapshot the native owner reads the contact index. It can
reuse rendered vCards for up to five seconds when the indexed revision
or complete source response matches. A confirmed repeat query within
that window skips remote reads. The next successful snapshot replaces
the set. Rebinding the account clears it. Data can remain allocated
during idle periods. Missing, invalid or changed records encountered
during a scan cannot fall back to an old vCard.

### Opt-in contact mutations

Configured mutations require both a device scope and an authenticated
owner policy. The device must have `contacts-write` to read and PUT cards
or `contacts-delete` for those privileges plus DELETE. Neither includes
calendar access. The owner independently requires `contacts` and the
matching `contact_write` or `contact_delete` permission.

Use `/vulti/contacts/<name>.vcf` with a UID digest or custom stem. Use
`If-None-Match: *` to create, or the exact strong ETag from a fresh GET
in `If-Match` to replace or delete. A replacement keeps the UID. The
gateway rereads the collection and checks device access immediately
before submission. The owner rechecks the UID and content digest. These
checks cannot rule out a concurrent change at the provider after the
last read.

Use a single UTF-8 vCard with VERSION 3.0 or 4.0, UID and FN. A phone
contact can omit EMAIL. The editor preserves groups, parameters, telephone
values, labels, structured names and addresses, photos and vendor extensions.
The signed public card contains the version, UID, FN, email addresses and
product identifier. Other fields stay in the signed, encrypted card.
The owner verifies the original signatures and matching UIDs before a
replacement or deletion. It rejects nested cards, ambiguous fields and
quoted-printable soft line breaks. A successful create returns 201. A successful replace
or delete returns 204. Read back the resource to obtain its new ETag.
The gateway sends one mutation and does not retry. On a lost response
or service error, inspect the resource before issuing another write.
Only synthetic peers have exercised this workflow.

### Opt-in calendar mutations

The gateway accepts PUT from a `calendar-write` device and both PUT and
DELETE from a `calendar-delete` device. Each scope grants calendar reads
and excludes contacts. The owner must separately allow `calendar_write`
or `calendar_delete`. The example Caddy proxy continues to reject writes.

Use `/vulti/<alias>/<name>.ics` with a UID digest or custom stem.
Creation requires `If-None-Match: *` and disables
overwrite. Replacements and deletions require a current strong ETag in
`If-Match`. The owner verifies the calendar and account pins, the opaque
event handle, both signatures and a fresh source digest before an edit.
A provider-side change between the final comparison and submission is
still possible. The gateway never retries a failed write. Read the current
record after a successful or ambiguous submission.

Use a master VEVENT inside VCALENDAR with VERSION 2.0, UID, DTSTAMP,
DTSTART, DTEND and SUMMARY. Use UTC values for timed events or matching
TZID parameters and local times from the [host zone database](../proton/transport/CALENDAR.md).
For an all-day event use `DTSTART;VALUE=DATE:20261224` and an exclusive
end such as `DTEND;VALUE=DATE:20261225`. All-day series use DATE-valued
exclusions. The owner accepts title or description changes while keeping
the original dates. Moving all-day events or converting them to timed
events is refused. A single event must fit
inside the configured window. A series must have an occurrence overlapping
the window. Read the whole series before editing or deleting its master.
LOCATION and DESCRIPTION are optional. The owner adds the organizer from
the approved address and increments the sequence on replacement. The
signed clear section carries the timing and organizer. The signed encrypted
section carries the title, location and description. Edits retain the
original shared key packet. Only events matching this canonical signed
layout are editable. Unsupported inputs include attendees, invitations,
alarms, local detached overrides and additional VEVENT properties.

Use RRULE for a series master, for example `FREQ=WEEKLY;BYDAY=MO,TH;COUNT=8`
starting on Monday or Thursday. Signed EXDATE values must denote distinct
occurrences. For a local series, use the same TZID as DTSTART or the
equivalent UTC instant. The owner resolves the offset on each excluded
date. The owner rejects conflicting remote recurrence metadata,
unsigned exclusions and replacements that remove the rule. Replacing the
master changes the entire series, including future occurrences. Deleting
it removes the entire series.

To move or edit one occurrence, follow the master with a VEVENT that
has the same UID, the original UTC start in `RECURRENCE-ID`, and its
own DTSTAMP, DTSTART, DTEND and SUMMARY. Omit the rule on the child.
A maximum of 16 detached instances can accompany a master. The owner
rejects an invalid or excluded original start, duplicate IDs, other UIDs
and `RANGE=THISANDFUTURE`. REPORT matches the replacement interval and
suppresses the original slot. To restore the original instance, remove
the child from the submitted resource. Removing a child also requires
the deletion permission on both device and owner.

The remote listing must include the master and detached records with
their RecurrenceID in the selected window. Each child is separately
signed and encrypted. The owner rechecks the master and visible children
before one batched sync. There is no provider transaction guarantee.
If any entry fails, inspect the current series before deciding how to
recover. Edits and ETags cover the displayed window. Avoid editing a
series with overrides outside that window or moving an instance beyond it.

The MCP worker uses separate owner permissions.
Pinned `read_event` and
`save_event` require `worker_calendar` and `worker_event_edit`. Creation
also requires `worker_event_create`. Pinned `create_event` accepts UTC
bounds and an optional `rrule` with `worker_calendar` and `worker_event_create`.
Pinned `update_event` accepts series text edits using `worker_event_edit`
when no overrides are present. For overrides use `save_event` with the
reviewed master and all visible child components.
For changes to a series schedule, submit the complete reviewed master via
`save_event`. Pinned `delete_event` requires
`worker_event_delete` in addition to the edit permissions. Use the
`read_event` ETag as the reviewed snapshot. The
[calendar tests](https://github.com/jpthor/vultimail/blob/a8c6253/proton/crypto/calendar_override_test.go) exercise these
paths with generated keys and mock HTTP responses only.

## Optional Linux staging templates

Configured mode accepts `VULTIDAV_PORT` as an optional nonzero decimal TCP
port from 1 through 65535. Omit it for a kernel-assigned port. Whitespace,
leading zeros, signs, hostnames and out-of-range numbers stop startup.
Binding is always limited to 127.0.0.1. An occupied port fails startup.
Synthetic mode rejects this variable.

The [systemd user service](deploy/vultimail-dav-blood.service) expects a
staged binary at `~/.local/libexec/vultimail-dav-blood` and the private
configuration directory `~/.config/vultimail-dav-blood`. It uses loopback
port 15232. Have the account owner supervise the matching authenticated
owner service separately. The gateway requires its socket for collection
requests. The unit does not perform login or set up accounts.

The optional [Caddy staging site](deploy/Caddyfile) listens only on
127.0.0.1 port 18443 for `dav.example.invalid`. It uses an internal TLS
certificate, disables automatic trust installation, and proxies only read
methods to port 15232. The file is a standalone example with global
settings. Validate it in an isolated Caddy instance. Both the owner token
and device secrets must stay out of proxy configuration. Protect proxy
logs and omit access logging, request dumps, caching and tracing.

These examples are separate from the installer. They do not supply
public DNS, public certificates, device provisioning, abuse controls or
remote writes. The underlying HTTP hop is plaintext on loopback. Do not
expose a configured gateway on an untrusted host or to outside clients.

## Offline verification

The Blood verification model covers all six combinations of client grant,
resource existence and current tag reachable through 42 transitions. A
negative control must detect a stale update. Another model covers all 32
combinations of device grant, presented credential, account binding, scope
and request method through 160 transitions. Generated tests exercise
multiget path isolation, stale deletes after resource recreation,
recurrence selectors, device grants and browser form validation.

## Before and after

| Path | Legacy gateway | Blood gateway |
| --- | --- | --- |
| HTTP | Waitress and Radicale | Loopback TCP, one request per connection |
| Identity | Enrolled devices and per-device grants | Reloadable per-device grants, one-use DAVx⁵ tickets, browser approvals and isolated tenants |
| Discovery | DAV principal and collections | OPTIONS, redirects, PROPFIND at depth 0 and 1 |
| Read | Proton-backed records | GET, HEAD and conditional GET via authenticated owner or synthetic store |
| Reports | Calendar and address book reports | Scoped queries, UTC event ranges and multiget for both collections |
| Sync | Snapshot history | Per-collection tokens and a journal of the last 32 revisions |
| Writes | Reviewed remote updates and optional deletion | Opt-in contact and solo event mutations and isolated in-memory fixture writes |

In the writable synthetic store only, create a new href with `If-None-Match: *`. Replace or delete using the exact
strong `If-Match` tag. Changing a UID, duplicating a UID within a collection
or sending a stale tag fails. GET preserves original resource bytes. An
empty sync token returns all resources. A subsequent level-1 sync returns
changes since that token, including 404 rows for deleted resources.
Old, foreign or invalid tokens require an initial sync.

## Limits

The configured server has four workers on one loopback socket and allows up to three
independent collection scans. The standalone server also enforces the lower
limit when `max_parallel` is below three. An overlapping scan for the same
account and collection or reaching the scan limit returns 503 with `Retry-After`.
Collection OPTIONS requests never require an owner scan. During a scan,
depth-zero PROPFIND requests for authorized collections on the same account
can still discover static properties without waiting for the owner. The
multistatus response marks the unverified sync token and change tags as
temporarily unavailable. Retry the collection report when the scan completes.
The HTTP read and write deadlines are five seconds each. Headers are
limited to 16 KiB and request bodies to 64 KiB. The synthetic store accepts up to
128 resources across both collections and 1 MiB per collection. The
parser accepts a subset of HTTP, XML, vCard and iCalendar. It rejects
chunked requests, DTDs, XML entities, scheduling and nested calendar
components. Calendar resources support a UTC master with detached UTC
overrides, local-zone masters and all-day events.
Daily, weekly, monthly and yearly rules support INTERVAL, COUNT or
inclusive UNTIL, and up to 128 matching-type EXDATE values. Daily and weekly
BYDAY lists must include the start weekday. Weekly rules honor WKST,
which defaults to Monday. Monthly and yearly rules support BYMONTH,
BYMONTHDAY, weekday lists, ordinal weekdays and bounded BYSETPOS.
Yearly ordinal weekdays require BYMONTH. Yearly BYSETPOS requires a
single selected month. A month without the selected day is skipped.
Time-range queries test occurrences and return the original series by
default. For supported local times, the server resolves each occurrence
through the host's IANA time zone database.
For series that begin before the configured window the remote listing
must include RRule. Range overrides, unsupported BY filters and RDATE
remain unavailable.

PROPFIND supports named properties, `propname`, `allprop` and `include`.
Unscanned collections report unavailable change tokens in a 503 property
status. REPORT supports address book and VEVENT property and parameter
filters, text and absence tests, CardDAV `anyof` and `allof`, partial field
selection and up to 64 direct-child multiget hrefs. Partial responses keep
the stored vCard version. For recurring calendars, [CalDAV expansion](https://www.rfc-editor.org/rfc/rfc4791.html#section-9.6.5)
uses a bounded UTC window, applies exceptions and detached instances, and
preserves the original resource ETag. The limits are 4,096 ordinary
occurrences and 8 MiB of expanded data per resource. Unsupported predicates
and cross-collection hrefs fail. OPTIONS advertises `calendar-access`
and `addressbook` according to the authorized collections.

Production use still requires a supervised TLS endpoint and validation
with target phones and live accounts. Synthetic checks cannot establish
provider interoperability or full DAV conformance. Keep the gateway on
loopback.

## Authenticated backend regression suite

Run `tests/build_native.sh` and `tests/check_auth.sh` from the repository
root. The mock-linked owner and the native gateway exchange encrypted
synthetic data in the detached occurrence regression. No live account
or production service is required.
