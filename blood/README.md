# VultiMail MCP worker in Blood

The Blood worker exposes the same 102 MCP tools as the fully authorized
Python worker. Each session advertises only its enabled tools. The existing
ProtonLite service still owns Proton authentication, account policy, approval
tokens, encryption and network requests. SimpleLogin uses its separate local
adapter. Neither SDK is linked into the Blood executable.

The [native staging package](../native/README.md) pairs this same worker
with native services covering a subset of the catalog. The catalog describes
the worker's dispatch capability. It does not guarantee every backend
implements all 102 operations.

Full installations select Blood on systemd and standalone Linux hosts.
The existing client command and enrollment remain unchanged. The compiler
is pre-alpha. The Python worker remains available for rollback.

## Linux release build

Use Linux x86-64 or ARM64, Clang 16 or newer, binutils and the corresponding
[Blood 0.0.22 archive](https://github.com/anomalyco/blood/releases/tag/v0.0.22).
Verify the archive against the SHA-256 pinned in the [workflow](../.github/workflows/blood.yml)
and add its extracted directory to PATH. Build without root privileges from
the repository root.

```sh
blood/build-linux.sh
blood/verify-linux.sh
blood/package-linux.sh
```

The build uses a generic CPU target, runs the release tests, checks the
glibc requirements and records source and binary digests. Packaging requires
a Git checkout with the worker files tracked. It writes an architecture-specific
archive in dist/. The archive includes the worker and manifest. Authenticate
the release separately, since the manifest only detects corruption and stale
builds. An extracted release needs no compiler. The owner services and the
Python fallback still use their pinned Python environments.

## Default and rollback

Use the [normal full installer](../CONNECTOR.md#before-installing). The systemd
unit selects /opt/vultimail/vultimail-blood. On standalone hosts the control
script passes that path to the supervisor after installation. The supervisor
drops privileges before executing the worker.

To revert, disconnect clients and repeat the full install command with the
same account options and `--python-worker`. Remove any manually installed
experimental ExecStart override first. Run the normal full install without
the flag to select Blood again. DAV-only and calendar-refresh operations do
not change the worker.

## Build and verify

Use [Blood 0.0.22](https://github.com/anomalyco/blood/releases/tag/v0.0.22)
with Clang on macOS arm64 or Linux. The [Linux workflow](../.github/workflows/blood.yml)
pins the x86-64 archive by SHA-256. From the repository root, with Blood on
PATH, a non-root user and a Python environment containing requirements.txt,

```sh
.venv/bin/python blood/generate_catalog.py --check
(cd blood && blood check && blood lint && blood test && blood build --release -o vultimail)
VULTIMAIL_BLOOD_BIN="$PWD/blood/vultimail" VULTIMAIL_BLOOD_BENCH=1 \
  .venv/bin/python -m unittest discover -s tests -p test_blood_worker.py -v
```

The [contract suite](../tests/test_blood_worker.py) starts local Unix sockets
and creates temporary fixture enrollments. It compares tool definitions,
defaults, structured responses, authorization and outgoing adapter requests.
It also tests denied calls, confirmation forwarding, UID mismatches, contact
diagnostics, large payloads and socket activation. Linux runs an additional
standalone supervisor test. Use `blood test --asan` in this directory for
AddressSanitizer, and omit VULTIMAIL_BLOOD_BENCH to skip measurements.

The optional benchmark measures process startup through MCP initialization
and peak resident memory through discovery and one synthetic search. It
excludes the owner services and does not measure Proton API performance.

## Worker contract

* [main.blood](main.blood) reads config.json from CREDENTIALS_DIRECTORY and
  serves one connection. Both supervisors pass a connected stream as standard
  input and output. Only synthetic tokens may use the temporary test socket
  overrides. The normal paths are fixed.
* [scope.blood](scope.blood) and [policy.blood](policy.blood) validate the
  configuration, intersect grants with enabled services, apply compound
  permissions and compute capabilities. The same visibility check guards
  discovery and calls. A failed availability probe reports unavailable.
* [rpc.blood](rpc.blood) handles the four handshake versions supported by the
  pinned Python SDK, ping, tool discovery and calls, plus empty prompt and
  resource listings. It logs tool names and outcomes without arguments.
* [arguments.blood](arguments.blood) validates the generated input schemas
  and applies defaults. [routes.blood](routes.blood) constructs adapter
  operations including pinned calendar identities and reviewed invitations.
  Clients cannot call private operations directly. Preview and confirmation
  are separate requests. The worker never supplies an approval on its own.
* [tools.blood](tools.blood) handles probes, arrival polling and response
  filtering. [diagnostics.blood](diagnostics.blood) preserves allowlisted
  contact recovery information. [adapter.blood](adapter.blood) verifies the
  owner UID before sending either token, bounds frames and applies one
  deadline per operation. Failed writes are never retried.

When changing a Python tool signature, regenerate the checked-in catalog with
`.venv/bin/python blood/generate_catalog.py`. Review policy, routing and
tests for semantic changes. The generator only inspects synthetic tool
registrations. Python is not needed at runtime by the Blood worker.

## Differences and rollout

JSON input types are strict. Unexpected keys, duplicate fields and coercible
strings in integer or Boolean fields are rejected. Private backend failures
produce sanitized errors. The server version identifies the Blood executable.
Requests within a session are processed serially. A cancellation notification
cannot interrupt an in-flight adapter request. MCP input frames are capped
at 8 MiB. SimpleLogin requires the same owner UID as ProtonLite.

## Linux staging

On a disposable systemd VM, run `sudo bash tests/blood_systemd.sh /absolute/path/to/worker`
after the non-root contract tests. It loads temporary socket and service
units with private fixture credentials, hides the real adapter paths and
checks isolation across two simultaneous clients. This test does not enroll
an account or communicate with Proton.
