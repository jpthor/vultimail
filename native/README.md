# Native Linux installation

Use an Ubuntu or Debian systemd host on ARM64 or x86-64. This
installer deploys the programs and units. Enrollment, private policy and
activation are separate. Use the migration option for an existing systemd connector.

## Build from a trusted checkout

Use Blood 0.0.22, Go 1.25+ with cgo, a C compiler, libcurl and SQLite development
files, binutils, the Clang AddressSanitizer runtime (libclang-rt-18-dev on
Ubuntu 24.04) and standard GNU tools. The first build fetches dependencies.
Run as a regular user from the repository root.

```sh
./install.sh --build
```

The archive contains a Blood installer, four native service programs,
systemd units, licenses, shell launchers and a sample TLS proxy configuration.
Python is absent from the build, archive and runtime.

## Install on a fresh host

Install socat, GnuPG, tzdata, libcurl, libsqlite3 and trusted CA certificates.
The optional `qrencode` program renders DAV pairing codes. Provide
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
adapter has stopped and released its socket. The owner can then reload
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
