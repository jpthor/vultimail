# Authenticated transport

The owner uses Blood HTTP framing and bounded gzip and deflate decoding.
Blood manages DNS deadlines, sockets, connection reuse and TLS through
OpenSSL. It also holds the owner lock, reads the private policy and streams
session records through GnuPG. The Go archive integrates Proton's SRP and
OpenPGP libraries. Neither owner variant needs Python to build or run.

## Build variants

From the repository root, use Blood 0.0.22, Go 1.25 or later with cgo,
a C compiler and OpenSSL development files. The first build fetches the
pinned test package and Go modules.

```sh
proton/transport/build.sh --mock --check
proton/transport/build.sh
```

* The first command builds `proton/build/vultimail-auth-mock`. Its C fixtures
  simulate API calls and uploads. The `vmfixture` Go tag enables the synthetic
  sign-in peer. This build stores synthetic session records unencrypted.
  Never use it with real accounts.
* The second command builds `proton/build/vultimail-auth`. It uses
  the Blood HTTPS implementation in `proton/vmhttp`. The production binary cannot switch
  to the mock transport or the in-process enrollment peer at runtime.
  Building it does not connect or log in.
* `--check` exercises response bounds, Go bridge fixtures and Blood tests
  including the verifier, seeded properties, fuzzing, ASan and release mode.

Run `tests/check_enrollment.sh` as an unprivileged user after building the mock.

The mock peer uses the upstream go-srp interoperability fixture, fresh
challenges and generated in-memory keys. Its fixed second-factor input only
exercises the control flow. No production login or keyring is needed.

## Transport boundaries

Blood validates the API path and each allowed query key before dispatch.
Account scope and permission checks belong to the authenticated owner.
The main transport accepts a fixed set of operations for authentication,
mail, calendar, contacts and filters. Drive uses a separate constrained
transport for API and storage requests. The main transport checks
certificates and hostnames, disables proxies, redirects and netrc, and never
logs response data. The owner controls refresh and retries. The FFI returns
one response through a 16 KiB initial span. Larger responses grow on demand
up to 8 MiB and transfer once without repeating the request.

Private enrollment runs separately from the MCP service. The [owner CLI](../ENROLLMENT.md)
reads private input from a foreground terminal. The synthetic enrollment
peer is restricted to mock builds. The persistence
gate requires a confirmed server proof, completion of required second-factor
checks, matching account and address, and an unlocked primary key. The
verifier covers these decisions. It does not prove the security of the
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
* `attachments` enables reads of numbered files independently of message text.
  See [outgoing mail](OUTGOING.md) for `draft`, `send` and file grants.
* `filters` enables rule management. Confirm the exact preview within five
  minutes. Changed destinations, rule inventory or selected messages
  invalidate approval. Obtain separate approval for every backfill.
  Match previews also require `content` and `folders`, and backfills require
  `organize`. Re-list after a failed mutation before considering a retry.
* `organize` permits single-message read status, star and folder changes.
  Both source and destination must be enabled. Sent and Drafts cannot be
  destinations. Delete moves to Trash.
* `empty_trash` and `empty_spam` independently permit permanent cleanup
  of the corresponding enabled folder. Report the preview count and obtain
  explicit approval. Confirm once within ten minutes. A changed set of
  eligible messages requires a new preview. Check the folder after an error.
* `content` also allows header search and conversation reads. Thread
  assembly requires Sent and the selected source folder. Bcc addresses
  can match a search but are omitted from the returned headers.
* `folders` adds top-level custom folders and labels to the selected system
  folders, including creation and renaming with `save_folder`. With `organize`, move targets a `Folders/name` directory and
  copy applies a `Labels/name` label. The owner resolves names afresh for
  each custom request. A folder recreated with a different provider ID
  cannot use a handle obtained from its predecessor.

The worker receives folder-scoped opaque handles. Before reading or editing a
message, the owner fetches its current ID, labels and sender and reapplies
the folder and sender policy. The owner issues each PUT once and checks the
provider's single-message result. An error can leave the result uncertain.
Inspect the source folder before attempting another action.

The [mail tests](https://github.com/jpthor/vultimail/blob/a8c6253/tests/check_native_mcp.sh) exercise only the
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

## Mixed MCP latency check

The owner enables TCP_NODELAY and keeps one idle API connection. Two
consecutive slow reads on a reused connection, with at most 64 KiB decoded
per read, retire the socket after delivery. The threshold is 120 ms for
mail labels (types 1 and 3) and message counts, since a custom folder listing
requests all three in sequence. Other API reads use 250 ms.
This can happen once per minute. The next request opens a new connection.
No request is replayed and no service status or folder count is cached.
Consecutive folder listings may reuse the label names and IDs for three
seconds from a successful refresh. A different operation, account rebind
or failed count ends reuse. Operations on custom folders resolve them afresh.

From a checkout, run `VULTIMAIL_BLOOD_BIN="$PWD/blood/vultimail" benchmarks/mcp-loopback.sh`
with a built worker. The benchmark builds a separate mock owner in a
temporary directory with HTTPS restricted to loopback. It checks calendar
and contact probes, five calendar listings and five folder listings in each
of five repetitions. One run uses a steady 30 ms delay. A second run delays
the first connection by 300 ms per request. A third changes the first
connection from 30 to 180 ms per request just before the first folder
listing. A fourth delays every connection by 180 ms per request. The test
checks all 25 count requests, 72 total requests, connection rotation and
median recovery. It does not include Drive, SimpleLogin or SSH.

On Linux, a separate zero-delay run keeps one worker and one mock owner
alive for 1,100 mixed calls. The test records RSS, swap, RSS plus swap and
peak RSS at 11, 550 and 1,100 calls and after ten idle seconds. This is a
short allocation check with small fixtures. VPS idle behavior can differ.
