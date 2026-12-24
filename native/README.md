# Native Linux staging package

Build with `native/package-linux.sh` on Linux ARM64 or x86-64. It requires
Blood 0.0.22, Go 1.25+ with cgo, a C compiler, libcurl development files,
binutils, the Clang AddressSanitizer runtime (libclang-rt-18-dev on
Ubuntu 24.04) and standard GNU tools. The first build fetches dependencies.
The archive contains four native programs and user unit templates.
It excludes Python, the reference SDK, mock transports and credentials.
Check a trusted archive's contents with `sha256sum -c SHA256SUMS` from
the extracted directory. The manifest checks integrity, not provenance.

The package does not activate or replace installed services. The owner
and DAV server require private configuration. See proton/AUTHENTICATED.md,
proton/aliases/README.md and dav-blood/README.md in the source tree.
Runtime dependencies include system libraries, trusted CAs, libcurl,
GnuPG for the protected session and a TLS proxy for external DAV.
The user units expect binaries in ~/.local/libexec. The MCP worker
expects a systemd credential named config.json and a dedicated worker
UID matching the owner policy. Never give it the owner credentials.
Do not mix the fixed owner sockets with existing running installations.

Live interoperability and complete suite coverage are pending. This
archive is for isolated staging. Keep the existing installation for
workflows unsupported by the native owner.

## Inspect an installation tree

From the extracted archive, run `./stage.sh /absolute/new-root owner-login`
with a nonexistent destination. This prepares a tree for inspection,
including the stdio relay (requires socat), system and user units and
all four binaries. It never runs them. It assumes /home/owner-login.
The system socket uses the existing vultimail-clients group. The service
uses a dedicated non-login vultimail-worker user with a stable UID, as
required by the owner socket policy. The staging tree does not create
users, groups, runtime directories or configuration. Ownership in the
tree belongs to the invoking user. Deployment needs root ownership for
system files and owner ownership for private files. Do not copy this
tree over a running VultiMail installation.
