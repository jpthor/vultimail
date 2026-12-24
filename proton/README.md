# In-tree ProtonLite candidate

For authenticated reads, see the [native owner](AUTHENTICATED.md). It builds
separately from both the offline SDK and the Python reference described here.

The installer still uses the [pinned reference wheel](../vendor/README.md).
The candidate can be built from this directory without that wheel. Its
Python sources came from all 28 modules of the pinned fork, including the
VultiMail patches. See [license](LICENSE) and [notices](../deploy/PROTONLITE-NOTICES.md).

## Standalone build

Run `tests/build_native.sh` from the repository root with Blood 0.0.22.
This builds and verifies the worker, SDK, fixture owner and DAV server
without Python. Initial dependency fetching needs network access.
[Benchmarks](../benchmarks/README.md) compare the standalone binaries.

| Component | Installed path | Blood development path |
| --- | --- | --- |
| MCP | Blood on Linux | Same worker, tested over a private socket with the Blood owner |
| SDK | Pinned Python wheel | `proton/build/vultimail-sdk` handles local JSON operations on stdio |
| Owner | Python provider | `proton/build/vultimail-owner` serves synthetic messages, folder operations, reviewed cleanup, contacts and calendar reads |
| DAV | Radicale and Waitress | [Blood server](../dav-blood/README.md) with sync, calendar reads and opt-in conditional contact writes |

The SDK accepts one UTF-8 JSON object per line, up to 8 MiB. For example

```sh
echo '{"op":"provider.text","args":{"value":"hello","limit":3}}' | proton/build/vultimail-sdk
```

The [dispatcher](blood/dispatch.blood) routes SDK transformations, mail and
contact workflows, SimpleLogin request planning, Sieve rules, API response
classification, authorization and Drive block ordering. It does not perform
network I/O. The owner is a separate executable. Its Unix socket requires
a private fixture directory, the same user ID and a public test token.
See the [integration test](../tests/test_blood_stack.py). Never use these
fixtures for real account data.

The [staged native package](../native/README.md) adds the authenticated
owner with SRP, protected sessions, HTTPS and selected mail and contact
changes. It also includes a [SimpleLogin service](aliases/README.md).
The existing installer keeps the Python provider for workflows that
still require it, including outgoing mail, Drive and calendar changes.

## Compare the optional hybrid wheel

Use Blood 0.0.22 on PATH and Python 3.12. From the repository root, run

```sh
python3.12 -m venv proton/build/venv
export PYTHON="$PWD/proton/build/venv/bin/python"
"$PYTHON" -m pip install --require-hashes -r requirements.txt -r requirements-protonlite.txt
tests/verify_worker.sh
proton/check.sh
```

Dependency installation and the initial fetch of the locked Blood test
package need network access. Tests use synthetic inputs and mock transports.
The comparison excludes private setup and live services. No login is needed.

`proton/build.sh` builds a local platform wheel with build tag `1blood`
and the same API version as the reference. The shared library is loaded
only from beside the Python binding. Source checkouts without a compiled
library use the Python paths. A broken library raises an error.
`proton/check.sh` installs the wheel under a temporary directory and
requires that its native library loads. It compares separate interpreters
and fails on skipped native tests. Neither script changes a connector.

## What Blood verifies

* [Worker discovery](../tests/worker_verify.blood) checks all 32 combinations
  of send, scheduling, organize, Trash access and sender presence. It exercises
  160 transitions through production parsing and discovery.
* [Approval checks](blood/verification_tests.blood) explore eight states
  and 40 transitions for one approval slot. The model tests the production
  decision function and assumes the host consumes attempts. A negative
  control must catch a deliberately omitted expiry check. Separate Python
  tests check actual slot consumption, account changes, expiry and replay.
* [API retries](blood/api_tests.blood) exercise five states and 20
  transitions. [Contact batches](blood/workflows_tests.blood) exercise
  16 states and 1,024 transitions for merge and recovery decisions.
* [Owner checks](blood/owner_verification.blood) cover four cleanup states
  and 28 transitions, plus 16 calendar access states and 64 transitions.
  [DAV write checks](../dav-blood/verification_tests.blood) cover six
  states and 42 transitions, including a negative control for stale ETags.
* The SDK runs four VM properties with 2,000 seeds and 500 fuzz cases each.
  The remaining 24 tests run in release mode and under AddressSanitizer.
  DAV adds three generated tests with 2,000 seeds each. These checks cover
  the declared properties and do not establish end-to-end service parity.
* The authenticated build checks 64 access states and 384 transitions.
  Its five generated properties run with 2,000 seeds and 500 fuzz cases
  each. The alias service checks all 8 grant combinations and 24 changes.

## Earlier hybrid library comparison

Apple Silicon macOS, Python 3.12, Blood 0.0.22 release build. Both versions
passed the same 73 offline tests. The expanded candidate now passes another 36 checks.
Median microseconds per call across seven batches of 1,000 calls, including
the JSON and ctypes boundary, from one run of [compare.py](compare.py).

| Operation | Reference | Candidate |
| --- | ---: | ---: |
| Grant decision | 0.440 | 4.862 |
| Header cleanup | 3.542 | 4.066 |
| Parse a small vCard | 2.543 | 3.713 |
| Fold a short calendar line | 2.703 | 6.750 |
| Fold a 12 KB calendar line | 57.963 | 55.429 |

Small calls cost more through the boundary. The long-line result varied
across runs. These are local microbenchmarks and exclude network latency.
Linux CI is configured for x86-64 and ARM64. See the [Linux measurements](../benchmarks/LINUX.md)
for the ARM64 tests and the [release limitations](AUTHENTICATED.md#release-limitations)
for remaining production work.
