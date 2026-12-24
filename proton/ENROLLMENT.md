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

The login checks the server proof, second factor, identity and mailbox
key before creating the GPG-protected session. Existing sessions cannot be
overwritten with this command. To intentionally replace a native login for
the pinned account, stop the owner service and use
`"$owner" --renew-login` instead. A rejected proof, second factor or wrong
identity leaves the old encrypted record in place. Replacement does not
revoke independent sessions on other devices.

Exit status 0 means success. Status 2 means setup, policy, permissions or
prior record checks failed. Status 5 means private input, authentication
or protected persistence failed. Unsupported CAPTCHA and hardware-key
challenges stop login. Stop on failure and resolve it privately before any
further attempt.

Have the administrator provision only `worker.json` via the native
installer's `--configure` input. Never grant the worker access to the
owner directory. Restart the service only after confirming the intended
socket and permissions on the host.

## Offline checks

`tests/check_enrollment.sh` accepts the mock-linked binary only. It uses
an ephemeral synthetic SRP peer and temporary private files to exercise
initialization, narrowing of migration scope, login, rejected renewal and
successful renewal. The test binary has no interactive secret prompt or
live transport. Real provider login, terminal interaction and GPG
persistence still require private validation.
