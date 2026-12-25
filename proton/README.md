# Native Proton owner

Blood handles the account policy, MCP and DAV requests, request validation,
resource conversion, review and write decisions. Go provides the SRP and
OpenPGP libraries and cryptographic bindings. Blood HTTP uses OpenSSL for TLS.
The owner uses GnuPG to protect its local session.

- [Private enrollment and migration](ENROLLMENT.md)
- [Owner permissions and verification](AUTHENTICATED.md)
- [Drafts and delivery](transport/OUTGOING.md)
- [Calendar writes and invitations](transport/CALENDAR.md)
- [DAV family invitations](transport/FAMILY.md)
- [Drive and folder membership](transport/DRIVE.md)
- [SimpleLogin](aliases/README.md)

For an offline build run `tests/build_native.sh` and `tests/check_auth.sh`
from the repository root as an unprivileged user. The standalone SDK and
fixture owner produced by `proton/native.sh` use synthetic data. Never deploy
fixture binaries or use them with real account data.

## Cryptography boundary

The [Blood owner](https://github.com/jpthor/vultimail/blob/56d784a/proton/authenticated/bridge.blood) selects SRP and OpenPGP operations.
It checks the server proof, builds signed messages, verifies context notations
and assembles the provider payloads. Each request owns a short-lived scope.
Blood releases that scope on success and on early return.

[The Go binding](https://github.com/jpthor/vultimail/blob/56d784a/proton/crypto/binding.go) exposes the pinned libraries through cgo.
It keeps library objects behind numeric handles and clears accessible secret
buffers on release. The owner still links the Go runtime. The other Go and
C files are offline fixtures or tests. The Linux build checks the production
source list and the binding's direct imports.

Run `proton/transport/build.sh --mock --check` for Blood checks, sanitizer
and release tests, loopback HTTPS, and synthetic packet vectors. Only the
mock build accepts the packet test command. It takes no live account data.
