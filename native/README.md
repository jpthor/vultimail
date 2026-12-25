# Native Linux installation

For an existing container without systemd, follow
[container migration and rollback](CONTAINER.md). The instructions
below cover Ubuntu or Debian systemd hosts on ARM64 or x86-64. This
installer deploys the programs and units. Enrollment, private policy and
activation are separate. Use the migration option for an existing systemd connector.

## Build from a trusted checkout

Use Blood 0.0.22, Go 1.25+ with cgo and the Clang AddressSanitizer runtime.
On Ubuntu 24.04 install `build-essential libssl-dev openssl sqlite3 clang-18 libclang-rt-18-dev`.
Blood HTTP frames requests and responses over verified OpenSSL connections.
The build does not need curl source archives or a source repository.
The first build fetches dependencies. Run as a regular user from the repository root.

```sh
./install.sh --build
```

The archive contains a Blood installer, four native service programs, the import and backup utility,
the stdio relay, the container supervisor, systemd units, licenses, a staging script
and a sample TLS proxy configuration. The DAV server generates its own QR codes.
DAV uses pinned Blood bsqlite for SQLite files and Blood time for TZif rules.
The sqlite3 CLI is used only to check database compatibility during testing.
The release links OpenSSL statically. Blood std.compress handles gzip and deflate.
The build checks the source tree for unexpected Go and C files. The remaining C files
support offline tests, including mock transports and terminal checks. The owner
links Proton’s SRP and OpenPGP libraries through [one Go binding](https://github.com/jpthor/vultimail/blob/56d784a/proton/crypto/binding.go). A C toolchain is
still required for cgo and the tests. Installing a prebuilt archive requires
no compiler on the target host.
The release check rejects shared third-party libraries in all eight executables.
Rebuild and redeploy when those libraries receive security updates.
Python is absent from the application and runtime.

## Install on a fresh host

Install GnuPG, tzdata and trusted CA certificates. Use a glibc system with
systemd, Bash and standard system administration tools. No separate relay
or QR renderer is needed. Provide
two different existing unprivileged accounts. Use trusted source and
archives only. Verify the archive digest independently before extracting.
The included checksums detect corruption but cannot authenticate a release.

From the source tree after building, run
`sudo ./install.sh BOT_LINUX_USER --owner OWNER_LINUX_USER`.
From a trusted extracted archive instead, change into `vultimail-native`,
check `sha256sum -c SHA256SUMS`, then run
`sudo ./install BOT_LINUX_USER --owner OWNER_LINUX_USER`.

The installer creates a non-login vultimail-worker account, adds the bot
to vultimail-clients, creates private policy and socket directories, and
installs root-owned executables under /opt/vultimail-native/libexec. User
units in /etc/systemd/user are restricted to the specified owner UID.
Restart the bot login to pick up group membership. On error inspect any
partially installed files and accounts before retrying. There is no
automatic rollback.

The services remain disabled. The human owner follows the private
[enrollment instructions](../proton/ENROLLMENT.md) using the printed
worker UID. An extracted archive includes ENROLLMENT.md. Never give the
worker the owner credentials. External DAV needs a TLS proxy.
Live interoperability still needs validation.

For a previous native release use [upgrade and rollback](UPGRADE.md). See
[backup and restore](RECOVERY.md) and [Android import](IMPORT.md) for
owner-approved data operations.

## Migrate an existing systemd connector

Append `--migrate` to the install command. The checked deployment requires
the same owner UID, bot membership in vultimail-clients, the existing relay,
standard units, a private root-owned configuration and owner-controlled
adapter directory. The installer creates a second pair of system units,
vultimail-native.socket and vultimail-native@.service, and a new
/etc/vultimail-native directory. It leaves the existing installation intact.
An existing /opt/vultimail-native directory blocks installation. This is
a migration from the legacy systemd layout, not an in-place binary upgrade.

The administrator exports only the existing worker scope with
`/opt/vultimail-native/install --export-policy`. Redirect stdout into a
private file with umask 077. Deliver the redacted export to the intended
login owner with mode 0600. It contains the owner UID, permitted services,
folders, grants and approved senders. The old IPC token is replaced by a
placeholder. Consult ENROLLMENT.md for profile preparation, reauthentication
and restrictions. The old session remains untouched.

## Provision and switch

The administrator reviews the scope and runs the following as root with
a protected copy of the new worker file. Only the worker file is needed.

```sh
/opt/vultimail-native/install --configure < /private/path/worker.json
```

The command validates the owner UID and worker schema. Migration also
checks the new scope against the original configuration and rejects
reused tokens and broader permissions. The installer writes config.json
once, in /etc/vultimail for a fresh installation or /etc/vultimail-native
for migration. Resolve any failure before proceeding.

Plan a maintenance window. Stop old clients, the old socket, the previous
owner and any services using the same ports or sockets. Confirm the old
adapter has stopped and released its socket. On a migration the installer
deliberately preserves the shared legacy relay. During the maintenance window,
save an administrator-only backup of `/usr/local/bin/vultimail-mcp`, then
install the verified archive's `vultimail-mcp` there as root with mode 0755.
Restore the backup if rolling back. Fresh native installs and their upgrades
install the compiled relay directly. The owner can then reload
their systemd user manager and start vultimail-auth.service. After verifying
the owner is healthy the administrator can enable the selected socket.
Use vultimail.socket on a fresh system or vultimail-native.socket for a
migration. Both use /run/vultimail.sock and must never run concurrently.
The old configuration remains available for rollback. Stop the new socket,
workers and owner before reverting. No cutover is automatic.

## Inspect without installing

From the extracted directory run `./install --stage /absolute/new-root owner-login`
as a regular user. This creates a separate inspection tree with the original
per-user templates, binaries and relay. No accounts or groups are created.
The host installer rewrites the unit executable paths and restricts them
to the owner. Do not copy the inspection tree over a running installation.

## Review an access change

Use a separate maintenance window from an upgrade. Stop the affected
clients and services. The owner follows the [private change
procedure](../proton/ENROLLMENT.md#change-one-sender-approval-or-enable-filters)
to prepare a new worker handoff. The administrator independently reviews
the exact change against the deployed policy.

As root set `admin=/opt/vultimail-native/install`. Feed the protected new
worker file to **one** of the following commands.

- `"$admin" --refresh-senders < /private/path/worker.json` appends one
  sender without changing unrelated grants.
- `"$admin" --enable-filters < /private/path/worker.json` adds filters
  without adding mail content or organization privileges.
- `"$admin" --attach-simplelogin < /private/path/alias-worker.json` adds
  a first, separately approved [alias adapter](../proton/aliases/README.md).
  This input is only the alias object with a separate random 64-character
  lowercase hexadecimal token and optional boolean write, forwarding and
  delete flags. Never include the API key. Store the owner's full credential
  as `~/.config/vultimail-aliases/simplelogin.json` with mode 0600. Check
  that the owner controls /var/lib/vultimail-simplelogin before starting
  the alias socket. Metadata-only worker policies must use read-only flags.

A fresh `--configure` also accepts that alias object as the top-level
`simplelogin` member of the administrator's copy. Migration requires
separate attachment after configuration. Preserve the owner's original
handoff file without aliases.

For sender and filter changes have the owner check and commit the owner
files first. If verification fails, roll back each pending side before
restarting. The administrator runs `"$admin" --rollback-access` to restore
the worker configuration or `"$admin" --commit-access` to close the change.
A different current file blocks automatic rollback. Keep the journal
private. After restart verify [connector capabilities](../CONNECTOR.md)
and the specific approval. No command here sends a message or creates a
filter.
