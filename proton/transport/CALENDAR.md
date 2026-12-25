# Native calendar writes and invitations

The Blood owner handles calendar selection, timing, approval, serialization
and delivery. It validates earlier card layouts and selects the packets to
verify, sign, encrypt or wrap for each recipient. The Go bindings call
Proton's OpenPGP library and keep the session key inside a single operation.
API requests and device writes never supply a session key.

## Approval and delivery

MCP callers request invitations through `create_event`, `update_event`,
`save_event` or `delete_event`. Supply an approved active sender and the
complete attendee list. An update also needs the current opaque event
handle and snapshot. List each removed guest in `remove_attendees`.
Deleting requires every current attendee in `attendees`. The combined
audience is limited to 25 distinct addresses excluding the organizer.

The first call returns a preview. Review the sender, calendar, timing,
series scope, content and both audiences with the owner. Only after explicit
approval, repeat the unchanged request with its confirmation. Each confirmation
is valid for five minutes and one use. The owner retains at most 32 pending
confirmations in memory. A process restart drops them.

The calendar write runs first. Only an accepted write can trigger mail.
Removed guests receive a cancellation containing the original times and
their own audience. Remaining and new guests receive a separate invitation.
A failure can leave the event saved and delivery unconfirmed. Inspect the
calendar and Sent before proposing another action. Never automatically
repeat a failed or uncertain submission.

DAV mutations remain restricted to solo events. Configured DAV reads can
include attendee data. DAV PUT cannot authorize guest mail or silently
drop attendees from a scheduled meeting.

## Time and recurrence

Use UTC `YYYYMMDDTHHMMSSZ` or supply local `YYYYMMDDTHHMMSS` and an IANA
timezone on creation. The host must supply TZif files in
`/usr/share/zoneinfo`. Local records use matching DTSTART and DTEND zone
names. The owner rejects missing local times and chooses the earlier instant
in a repeated hour. The signed card preserves the wall clock and zone.
Previews show UTC instants and the recurrence zone. Queries resolve each
local occurrence separately. For future dates the reader uses month/week/day
rules from the TZif trailer where available.

Recurring invitations apply to an entire timed series. A change to a series
cannot reschedule it or change its recurrence rule. Supported frequencies
are daily, weekly, monthly and yearly, with interval, count or inclusive
until. Daily and weekly rules can select weekdays. Weekly intervals honor
WKST. Monthly and yearly rules support BYMONTH, signed BYMONTHDAY, weekday
lists and BYSETPOS. Use a single explicit month for yearly position
selection and an explicit month list for numbered yearly weekdays.
The initial date must satisfy the rule. Local times before 1970, embedded zone definitions,
local detached overrides, arbitrary BY filters, all-day
invitations and range overrides remain unsupported. Detached UTC solo
events follow the [DAV rules](../../dav-blood/README.md).

## Offline checks

Run `tests/check_auth.sh` from the repository root. For an isolated run after
building the mock owner, use the following commands.

```sh
VULTIMAIL_AUTH_MOCK_BIN="$PWD/proton/build/vultimail-auth-mock" \
  go -C proton/crypto test -tags vmfixture -count=1 \
  -run '^TestCalendar(Invitations|GuestEnvelope|Seal)$' .
```

These tests use generated identities, synthetic HTTP replies and an isolated
Unix socket. They provide no evidence of live account interoperability.
