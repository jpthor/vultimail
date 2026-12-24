# Authenticated transport

The owner binary runs Blood and calls two native dependencies. The libcurl
binding in this directory transports JSON over HTTPS. The Go archive
integrates Proton's SRP and OpenPGP libraries, and connects protected
session storage to the owner's GPG environment in the real build. No
Python interpreter is needed to build or run either owner variant.

## Build variants

From the repository root, use Blood 0.0.22, Go 1.25 or later with cgo,
a C compiler and libcurl development files. The first build fetches the
pinned test package and Go modules.

```sh
proton/transport/build.sh --mock --check
proton/transport/build.sh
```

* The first command builds `proton/build/vultimail-auth-mock`. Only this
  binary uses `mock.c` and the `vmfixture` Go tag. Mock data is synthetic
  and its storage is unencrypted. Never use it with real accounts.
* The second command builds `proton/build/vultimail-auth`. It uses
  `https.c` and a separate archive. The production binary cannot switch
  to the mock transport or the in-process enrollment peer at runtime.
  Building it does not connect or log in.
* `--check` exercises response bounds, Go bridge fixtures and Blood tests
  including the verifier, seeded properties, fuzzing, ASan and release mode.

Run the optional synthetic enrollment comparison with Python 3.12 on
an unprivileged account. It uses the test binary and ephemeral inputs only.

```sh
VULTIMAIL_AUTH_MOCK_BIN="$PWD/proton/build/vultimail-auth-mock" \
  python3 -m unittest discover -s tests -p test_authenticated_enrollment.py
```

The mock peer uses the upstream go-srp interoperability fixture, fresh
challenges and generated in-memory keys. Its fixed second-factor input only
exercises the control flow. No production login or keyring is needed.

## Transport boundaries

Blood validates the API path and each allowed query key before dispatch.
Account scope and permission checks belong to the authenticated owner.
The transport accepts enumerated GETs, fixed authentication operations,
four mail PUT endpoints for read status and labels, and single-contact
create, update and delete requests. It constrains HTTPS to
the compiled Proton Mail origin, checks
certificates and hostnames, disables proxies, redirects and netrc, and never
logs response data. The owner controls refresh and retries. The FFI returns
one response through a 16 KiB initial span. Larger responses grow on demand
up to 8 MiB and transfer once without repeating the request.

Private enrollment runs separately from the MCP service. It rejects direct
TTY, file and socket input, requires a single bounded record from an inherited
anonymous pipe and fails closed on unsupported challenges. The persistence
gate requires a confirmed server proof, completion of required second-factor
checks, matching account and address, and an unlocked primary key. The
verifier covers these decisions; it does not prove the security of the
libraries, the remote endpoint or the entire application.

## Mail operations

The owner defaults to inbox metadata. Both the worker configuration and
the owner's private policy must authorize a tool. The optional owner
`folders` array selects system folders from `INBOX`, `Archive`, `Trash`,
`Spam`, `Sent` and `Drafts`. An absent array selects only `INBOX`.
The owner checks its own `grants` array independently of the worker.

* `content` enables folder counts, paging, arrival cursors and encrypted
  message bodies with attachment names. A full-text search decrypts at most
  ten messages per request. Reads return up to 12,000 Unicode characters.
  HTML messages receive a basic text projection. Nested MIME decoding is limited.
* `attachments` requires `content` and enables attachment reads.
  See [outgoing mail](OUTGOING.md) for `draft`, `send` and file grants.
* `filters` enables rule management. Confirm the exact preview within five
  minutes. Changed destinations, rule inventory or selected messages
  invalidate approval. Obtain separate approval for every backfill.
  Match previews also require `content` and `folders`, and backfills require
  `organize`. Re-list after a failed mutation before considering a retry.
* `organize` permits single-message read status, star and folder changes.
  Both source and destination must be enabled. Sent and Drafts cannot be
  destinations. Delete moves to Trash. The service has no endpoint for
  permanent removal.
* `folders` adds top-level custom folders and labels to the selected system
  folders. With `organize`, move targets a `Folders/name` directory and
  copy applies a `Labels/name` label. The owner resolves names afresh for
  each custom request. A folder recreated with a different provider ID
  cannot use a handle obtained from its predecessor.

The worker receives folder-scoped opaque handles. Before reading or editing a
message, the owner fetches its current ID, labels and sender and reapplies
the folder and sender policy. The owner issues each PUT once and checks the
provider's single-message result. An error can leave the result uncertain.
Inspect the source folder before attempting another action.

The [mail tests](../../tests/test_authenticated_mail.py) exercise only the
mock-linked owner with temporary inputs and ephemeral OpenPGP keys. Real
account and provider interoperability are unverified.

## Contact mutations

The owner and gateway must both authorize a change. The Blood transport
constructs a single-contact POST with overwrite disabled, a PUT targeting
one contact ID, or a PUT with one ID at the delete endpoint. Contact
deletion is permanent. No mutation is automatically retried.

The owner signs the public vCard and signs and encrypts the optional
private section with the active primary user key. The two cards must have
the same UID. The editor supports a restricted field set. Before replacing
or deleting an existing card, the owner verifies detached signatures under
one active user key and compares the current record with its snapshot.
An unsupported layout or failed verification stops the change. The
provider can still change between the final check and the network write.

The mock build alone accepts `VM_CONTACT_CAPTURE=1` to capture synthetic
requests for assertions in the private test directory. Tests use one
exclusive file per operation. An existing file prevents a second capture.
