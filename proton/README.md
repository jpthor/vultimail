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
