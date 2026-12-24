# Native Linux installation

Use a fresh Ubuntu or Debian systemd host on ARM64 or x86-64. This
installer deploys the programs and units. Enrollment, private policy and
activation are separate. It will refuse an existing VultiMail installation.
It does not translate existing credentials, settings or approvals.

## Build from a trusted checkout

Use Blood 0.0.22, Go 1.25+ with cgo, a C compiler, libcurl development
files, binutils, the Clang AddressSanitizer runtime (libclang-rt-18-dev on
Ubuntu 24.04) and standard GNU tools. The first build fetches dependencies.
Run as a regular user from the repository root.

```sh
./install.sh --build
```

The archive contains a Blood installer, four native service programs,
systemd units, licenses, shell launchers and a sample TLS proxy configuration.
Python is absent from the build, archive and runtime. The source checkout
retains the reference implementation and its test harness.

## Install on a fresh host

Install socat, GnuPG, tzdata, libcurl and trusted CA certificates. Provide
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

The services remain disabled. Before enabling any units, the owner must
prepare private settings, including a protected Proton session, a matching
worker_uid and root-owned /etc/vultimail/config.json for the worker.
Consult proton/AUTHENTICATED.md, proton/aliases/README.md, dav-blood/README.md
and native/COVERAGE.md in the source tree. Never give the worker the owner's
credentials. External DAV also needs a TLS proxy. Live interoperability
and automated native enrollment are pending.

## Inspect without installing

From the extracted directory run `./install --stage /absolute/new-root owner-login`
as a regular user. This creates a separate inspection tree with the original
per-user templates, binaries and relay. No accounts or groups are created.
The host installer rewrites the unit executable paths and restricts them
to the owner. Do not copy the inspection tree over a running installation.
