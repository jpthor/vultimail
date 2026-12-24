# Staged authenticated Proton owner

The owner runs Blood for authorization, account binding, session refresh,
read requests and conversion to DAV records. Native dependencies include
libcurl, Proton's Go SRP and OpenPGP libraries, and GnuPG for local session
storage. The owner and gateway run without Python. The production installer
still provisions the Python services.

## Offline validation

With Blood 0.0.22, Go 1.25 or newer, cgo, a C compiler and libcurl development
headers installed, run these commands from the repository root.

```sh
tests/build_native.sh
tests/check_auth.sh
```

The second script uses the development environment at `.venv/bin/python`
to drive integration tests. It runs Blood verification, generated tests,
fuzz cases, release and AddressSanitizer tests and builds two executables.
Only `proton/build/vultimail-auth-mock` runs in integration tests. Its
transport and storage are replaced at link time. The fixture supplies
ephemeral keys and a synthetic SRP peer. Never install the mock binary.
To compile the real executable alone, run `proton/transport/build.sh`.
See [transport](transport/README.md) and [Linux results](../benchmarks/LINUX.md).

## Service boundary

The [user unit](deploy/vultimail-auth.service) describes the private owner
process. It expects the real binary under `~/.local/libexec`, a dedicated
non-root account and an owner-controlled absolute `VULTIMAIL_AUTH_DIR`
with mode 0700. The directory holds a private `policy.json` (0600), an
exclusive lock and a GPG-encrypted session. The unit never enrolls an
account or automatically retries a failed login. The owner needs a working
`/usr/bin/gpg` and access to its own key. No unit is installed automatically.

| Policy field | Meaning |
| --- | --- |
| fingerprint | Full 40 or 64 hexadecimal digit GPG fingerprint |
| user_id, address | Expected Proton user ID and active address |
| token | Private IPC secret, 64 random hexadecimal characters |
| mail | Permit recent inbox metadata |
| blocked_senders | Array of blocked sender addresses or domains |
| contacts | Permit contact reads |
| calendar_id | Pinned calendar ID, empty to disable |
| worker_uid | Optional nonzero numeric UID for the separate metadata worker |

By default the socket is `$VULTIMAIL_AUTH_DIR/socket` with mode 0600.
The [configured DAV gateway](../dav-blood/README.md) runs as the owner,
checks the socket peer and uses its own per-device permissions. It binds
to loopback. Keep the owner directory separate from the gateway configuration.

Specifying a different worker UID with mail enabled selects the shared
`/var/lib/vultimail-protonlite/adapter.sock` instead. The parent directory
must belong to the owner with mode 0711. The service refuses to replace
an existing shared socket. It checks the kernel peer UID and token and
restricts the worker to inbox metadata. This option conflicts with an
installed owner using that path. Do not point it at a running installation.

## Release limitations

The tests cover simulated login, server proof and second-factor decisions,
session rotation, account mismatches and encrypted records. Real Proton
interoperability, owner-side setup, GPG persistence and live service
operation remain unvalidated. Enrollment needs a separate private launcher.
Unsupported challenges stop enrollment. Calendar key signatures are checked.
Record rendering does not establish authenticity of every record signature.

The inbox searches the latest 100 entries, returning at most 50. There is
no authenticated message body, send, remote mutation, Drive or SimpleLogin
support here. Configured DAV is read-only, with bounded collections and a
31-day window. Recurring events are unsupported. Keep the existing services
for production until these limitations and deployment checks are resolved.
