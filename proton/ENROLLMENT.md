# Native owner enrollment and migration

These operations are for a human login owner on the Linux host. Keep
the owner account separate from the bot, worker and administrator. Never
ask an agent to enter secrets, launch a sign-in or read session files.
The commands below assume the native installation under
`/opt/vultimail-native`. No Python interpreter is required.

The owner needs a working private GnuPG setup, the full fingerprint of
the intended encryption key and trusted account identifiers. The login
checks the Proton user ID and active address against those identifiers
before saving the session. If these identifiers are unavailable, stop
and establish them privately first. No automatic account selection occurs.

## Prepare a private profile

Choose a new empty directory with mode 0700. Run as the owner without
sudo. Keep the input profile outside the new directory, in a private
location owned by that login. Set the profile mode to 0600.

```sh
umask 077
export VULTIMAIL_AUTH_DIR="$HOME/.local/share/vultimail-auth"
install -d -m700 "$VULTIMAIL_AUTH_DIR"
owner=/opt/vultimail-native/libexec/vultimail-auth
```

For a fresh metadata-only installation, a profile looks like this.
Replace the placeholders privately. The worker UID is the number
assigned by the installer. The user ID is the Proton account ID.

```json
{
  "fingerprint": "REPLACE_WITH_FULL_GPG_FINGERPRINT",
  "user_id": "REPLACE_WITH_PROTON_USER_ID",
  "address": "owner@example.invalid",
  "worker_uid": 999,
  "mail": true,
  "blocked_senders": [],
  "folders": ["INBOX"],
  "grants": []
}
```

See [the owner policy](AUTHENTICATED.md) for optional services and
permissions. Exclude tokens, passwords and login codes. Use the
account's sign-in address. A folder list must include INBOX.

For a **fresh installation** run this once.

```sh
"$owner" --init "$HOME/native-profile.json"
```

## Migrate a ProtonLite account

Keep the old installation and encrypted state intact. Use the same owner UID.
Ask the administrator for the redacted worker export produced by
`/opt/vultimail-native/install --export-policy`. Receive it as a private
0600 file owned by the login owner. Never copy the previous protected
session, credentials or a browser token. The owner creates a new profile
with the prior account pins, blocked senders, folder restrictions and
service settings. A worker export cannot reconstruct the owner's private
policy. Verify those settings independently, including the exact Drive root,
approved destinations and calendar ID. If any required pin or restriction
is unknown, stop before migration.

Run the migration command **instead of** initial setup.

```sh
"$owner" --migrate "$HOME/native-profile.json" "$HOME/worker-export.json"
```

Omitting `grants`, `folders` or `senders` imports that setting from the
export. Only supported mail grants transfer. Explicit lists must be
subsets. Permanent cleanup grants require explicit selection in the new
profile as well as prior authorization in the export. For example the metadata-only profile above deliberately drops
mail grants. The owner must explicitly select previously approved optional
services and their permissions. The importer rejects new worker grants,
Drive ACL administration and DAV writes. Device pairing, SimpleLogin and
legacy credentials do not transfer. Only enable the native services after
reviewing the resulting scope and arranging an administrator cutover.
Do not run two owners on the same socket.

## Sign in privately

Both initialization modes generate a fresh random IPC token and write
`policy.json` for the owner and `worker.json` for administrator provisioning.
These are private files. The second contains the owner UID and worker
scope. No secrets are printed. An existing destination or unexpected
file aborts preparation. After a failed write, inspect the private
directory and use a new empty one if needed.

With the owner service stopped, run this on the owner's own foreground
terminal. It requires a controlling terminal with echo disabled during
secret entry. Leave unused optional fields blank.

```sh
"$owner" --login
```

If Proton requests a CAPTCHA during sign-in, user lookup or key loading,
the native owner command displays a private link on the controlling
terminal. Use only a private, unrecorded terminal. Open the link yourself
in a trusted browser, confirm the host is `verify.proton.me`, complete the
challenge and type `YES` in the same terminal. Never paste the link,
terminal transcript or login code into chat. Any other answer cancels.
The limit is two challenges per attempt, each with at most ten minutes
or the remaining challenge lifetime. A repeated challenge on the same
lookup stops login. No second command or bot is involved. Enter a fresh
authenticator code only if prompted after the server proof succeeds.

The login checks the server proof, second factor, identity and mailbox
key before creating the GPG-protected session. Existing sessions cannot be
overwritten with this command. To intentionally replace a native login for
the pinned account, stop the owner service and use
`"$owner" --renew-login` instead. A rejected proof, second factor or wrong
identity leaves the old encrypted record in place. The candidate also has
to see every selected calendar and every approved sender with sending
enabled and an address key. A failed check leaves the old record in place.
Replacement does not
revoke independent sessions on other devices.

Exit status 0 means success. Status 2 means setup, policy, permissions or
prior record checks failed. Status 5 means private input, authentication
or protected persistence failed. Interactive commands print the failing
stage to standard error. A stage identifies the failed check and may
have several causes. Unsupported verification methods and hardware-key
challenges stop login. Stop on failure and resolve it privately before any
further attempt.

Before handing off, run `"$owner" --check-access` privately. It checks
that the owner-generated `worker.json` still matches the reviewed policy,
binds the session to the expected account and verifies any selected sender
and calendar IDs. A successful check prints nothing. A mismatch stops with
status 2 or 3. This check does not exercise a running worker or inspect
mail, event contents, contact records or Drive files.

Have the administrator provision only `worker.json` via the native
installer's `--configure` input. Never grant the worker access to the
owner directory. Restart the service only after confirming the intended
socket and permissions on the host.

## Private identity and calendar review

These one-shot commands require the owner service to be stopped. Keep
their output private. Only the login owner should run them.

| Owner option | Result |
| --- | --- |
| `--unlock` | Opens the local protected session without contacting the provider or printing its contents |
| `--identity` | Account ID and active send-capable addresses |
| `--calendars` | Same fields plus calendar IDs and names |
| `--calendar-inventory` | Account ID and calendar IDs, names and owner addresses where available |

To change an existing editable calendar selection, pause device sync
and review `"$owner" --calendar-inventory`. Prepare a private mode-0600
JSON file containing the reviewed account ID, the complete existing
alias-to-ID mapping and the complete ordered list of desired IDs.
For example, this promotes a shared calendar and retains the former
default as a secondary calendar.

```json
{
  "user_id": "REPLACE_WITH_VERIFIED_ACCOUNT_ID",
  "previous": {"default": "ORIGINAL_ID", "calendar-2": "SHARED_ID"},
  "selected": ["SHARED_ID", "ORIGINAL_ID"]
}
```

After approval, run `"$owner" --select-calendars "$HOME/selection.json"`.
The first ID becomes the default. Omitted calendars lose access, surviving
secondary calendars keep their aliases and new aliases never reuse removed
slots. A missing ID, duplicate ID, stale previous mapping or mismatched
account prevents the change. The owner atomically updates its calendar
pins while preserving other settings and the worker token. Run
`--check-access` again before restarting. Review the separate DAV calendar
and device pins before resuming sync. No device gains a new grant from
this command.

## Change one sender approval or enable filters

This is a **human owner** operation. Stop the worker and owner services
and pause DAV. Use the original private directory and the same owner UID.
Keep all request files private with mode 0600. These commands consume the
existing authenticated session. They never create a Proton address.

To append one active sender, inspect `"$owner" --identity`, verify the
account, domain and exact requested address privately and obtain explicit
owner approval. Use a file containing the account ID, the exact current
approved sender list in order and the one new address. For example,

```json
{"user_id":"VERIFIED_USER_ID","previous":["owner@example.invalid"],"address":"other@example.invalid"}
```

Run `"$owner" --refresh-senders "$HOME/sender-change.json"`. The operation
preserves every existing sender and leaves draft and send grants unchanged.

To enable filters, obtain explicit approval separately. Put the complete
ordered list of current **mail** grants in `previous`. For example,

```json
{"user_id":"VERIFIED_USER_ID","previous":["content","folders"],"enable":true}
```

Run `"$owner" --enable-filters "$HOME/filter-change.json"`. Only the
`filters` grant is added. Backfills still require separate permissions and
confirmation.

For either change, follow this sequence before restarting services.

1. Run `"$owner" --check-access`. Keep `access.pending` private and in
   place. It contains the old owner policy for recovery.
2. Deliver only the updated private `worker.json` to the administrator
   for the matching installer operation. If the administrator rejects
   the change, run `"$owner" --rollback-access` to restore both owner files.
3. After the admin stages the matching change, run
   `"$owner" --commit-access`. If this succeeds, the administrator can
   commit the worker change too. Verify approved scope via MCP after restart.

The owner rechecks the bound account and approved inventory before writing
and again on check or commit. A failed inventory check attempts automatic
rollback of the matching pending owner files. The administrator must
separately undo any staged worker change. Stop on failure. If an interrupted
operation leaves `access.pending`, use `--rollback-access` offline as the
owner. Recovery refuses to overwrite unexpectedly changed files. Never
delete the journal or broaden permissions to resolve a mismatch.

## Prepare a DAV device

Stop the owner before this one-shot operation. The server uses the same
owner login for DAV and MCP if both services are enabled. The profile
needs `"contacts": true`. To include a calendar, approve its
`calendar_id` and any additional named pins in the owner profile.

Prepare a private mode-0600 plan with the exact account and address.
Choose an increasing UTC interval of at most 31 days. A calendar plan
includes the default and any reviewed secondary mounts. Supply the exact
ID for each alias. For contacts alone, use `"calendars": []`.

```json
{
  "user_id": "REPLACE_WITH_VERIFIED_ACCOUNT_ID",
  "address": "owner@example.invalid",
  "start": "20261201T000000Z",
  "end": "20270101T000000Z",
  "calendars": [
    {"alias":"default","id":"REPLACE_WITH_VERIFIED_CALENDAR_ID","title":"My calendar","color":"273EB2"}
  ]
}
```

```sh
umask 077
export VULTIDAV_CONFIG_DIR="$HOME/.config/vultimail-dav-blood"
install -d -m700 "$VULTIDAV_CONFIG_DIR"
"$owner" --dav-candidate "$VULTIDAV_CONFIG_DIR" "$HOME/dav-plan.json"
```

The owner checks its authenticated account, address, calendar inventory
and sender approvals, then stores a private `candidate.json` with verified
pins, the owner socket, token and zero devices. It refuses existing
candidates and configurations. Keep the directory private. Never send
this file to the bot or administrator. Start the intended owner service,
then run the gateway's `enroll` (or `enroll --contacts-only`), `check` and
`pair` commands from the DAV guide as the login owner. Pairing uses the
owner's terminal. An unexpected interruption may leave a stale socket.
The owner reclaims it only if the owner, account, path and recorded file
identity match and the endpoint explicitly refuses a connection. Stop
and inspect a preexisting or live endpoint before retrying.

## Dedicated DAV-only owners for a family

Use one private directory per label. For `alex`, set
`VULTIMAIL_AUTH_DIR=$HOME/.local/share/vultimail-dav-owners/alex` and
create it empty with mode 0700. Replace `--init` with
`"$owner" --init-dav "$HOME/alex-profile.json"`. Include the fingerprint,
account ID, address, `"contacts":true`, `"blocked_senders":[]`, optional
calendar pins and only explicitly authorized DAV write or delete flags.
Omit worker, mail, sender and Drive fields. The dedicated owner creates
no worker handoff and listens only at its own private socket. Keep the
socket path within 100 bytes.

Complete private login as above and generate the candidate into the
gateway's separate mode-0700 state directory for `alex`. For the standalone
TOML layout, match the account address, calendar titles, colors and alias
order exactly. Start the installed user unit `vultimail-auth@alex.service`
and use the standalone gateway's `enroll alex` command. Repeat for each
additional label. Never run both a shared and dedicated owner against
the same state directory.

## Offline checks

`tests/check_enrollment.sh` accepts the mock-linked binary only. It uses
an ephemeral synthetic SRP peer and temporary private files to exercise
initialization, narrowing of migration scope, login, rejected renewal and
successful renewal. The test binary has no interactive secret prompt or
live transport. Real provider login, terminal interaction and GPG
persistence still require private validation.
