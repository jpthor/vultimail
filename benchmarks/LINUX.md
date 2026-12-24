# Native runtime measurements on Linux ARM64

Ubuntu 24.04.5 LTS, kernel 6.8.0-155-generic, glibc 2.39, CPython 3.12.3,
Blood 0.0.22 in generic CPU release mode, Clang 18.1.3 and Go 1.27.5.
The disposable guest ran under QEMU 11.2 with Apple Hypervisor acceleration,
six virtual CPUs and 8 GiB of RAM.

## Scope

The [raw measurements](linux-arm64.jsonl) are local, serialized workloads.
Each implementation ran in seven fresh processes, alternating launch order.
After checking output and warming up ten calls, the harness took the median
of seven batches of 50 calls. Tables show the median across processes.
Scheduling variation was substantial. Treat these as estimates for this
specific machine. They do not forecast real network, login or bulk sync
performance.

- **Inbox** exercises the authenticated request path with public synthetic
  account data. The Python SDK and the Blood owner retrieve the same JSON
  fixture at the HTTP transport boundary. Each timed call opens a fresh
  Unix socket. Response validation includes the exact resulting message.
- **Configured DAV** runs both the Python/Radicale and Blood gateways
  against the same native mock-linked owner implementation, in separate
  runs. Each sample starts a fresh synthetic account. OpenPGP keys and
  encrypted records are generated before timing. The CardDAV query
  checks the UID, name and email of the returned contact. Both gateways
  use their own caching and authorization paths. The Python reference
  uses a benchmark device matcher with one configured identity. The Blood
  server reloads a private configuration and checks scope and account pins.
  Requests use loopback HTTP with a new connection each time, without a
  reverse proxy or TLS. Discovery exercises collection metadata only.
- **Fixture DAV** is the earlier standalone synthetic server mode with
  in-memory records. It has no owner round trips.
- **SDK** measures framed JSON request and response over stdio for local
  transformations. It is separate from the authenticated owner.

## Latency and footprint

| Workload | Python µs (IQR) | Native µs (IQR) | Python / native |
| --- | ---: | ---: | ---: |
| Inbox listing | 68.35 (67.92–70.46) | 40.34 (35.19–42.05) | 1.69× |
| Header cleanup | 45.93 (37.87–74.88) | 30.64 (30.15–42.55) | 1.50× |
| Parse a vCard | 48.92 (36.34–60.75) | 31.81 (28.21–36.72) | 1.54× |
| Fold 12 KB calendar line | 207.63 (191.60–252.49) | 63.57 (60.64–67.49) | 3.27× |
| Fixture DAV discovery | 440.74 (395.39–505.09) | 102.74 (85.18–114.94) | 4.29× |
| Configured DAV discovery | 433.81 (408.68–507.63) | 118.55 (75.33–143.56) | 3.66× |
| Encrypted contact REPORT | 340.56 (280.29–432.83) | 693.43 (580.91–891.79) | 0.49× |

Parentheses contain the interquartile range across process medians.
The configured native REPORT took 104% longer in this run. Both paths
used the same native owner code to decrypt an encrypted card. A separate
Linux file-open trace of 18 REPORTs per gateway showed one read of
`contact.json` for the Python gateway and 18 for Blood. Python served
warm cached results, while Blood retrieved and decrypted on each request.
This measures the cost of the different refresh policies as well as HTTP.

| Process | Python peak MiB | Native peak MiB | Peak reduction | Python app KiB | Python with dependencies MiB | Native executable MiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Owner | 43.80 | 9.36 | 78.6% | 412.93 | 19.79 | 7.65 |
| SDK | 44.69 | 2.06 | 95.4% | 360.97 | 19.74 | 0.88 |
| Fixture DAV | 31.33 | 1.96 | 93.7% | 58.49 | 34.58 | 0.82 |
| Configured DAV | 31.35 | 2.05 | 93.5% | 58.49 | 34.58 | 0.82 |

Linux memory figures use the gateway or owner process's VmHWM after
the workload, before shutdown, from /proc. Using wait4 alone would also
count the Python launcher's resident memory inherited before exec.
Shared pages are included. Gateway figures exclude the separate owner.
The table lists application bytes and installed dependency files separately
from the Python interpreter, standard library, bytecode and system libraries.
Python application size counts uncompressed source in the wheel, adding
the owner service, lite and providers for mail. DAV uses vultimail_dav.py.
The Python SDK and mail rows share dependency files. The compiled programs
include runtime code. The mock owner's size includes its Go archive and
fixture transport. Its libcurl-linked counterpart was built separately
at 7,952,528 bytes (7.58 MiB) and never connected to a service.

## Reproduce

Use a non-root Linux environment with the tools above, Go, libcurl
development headers, and the repository's Python dependency locks.
Run these commands from the repository root.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r requirements-dav.txt
python3 -m venv proton/build/venv
export OWNER="$PWD/proton/build/venv/bin/python"
"$OWNER" -m pip install --require-hashes -r requirements.txt -r requirements-protonlite.txt
(cd proton/blood && blood pkg fetch)
tests/build_native.sh
tests/check_stack.sh
proton/transport/build.sh --mock --check
VULTIMAIL_BLOOD_BIN="$PWD/blood/vultimail" \
VULTIMAIL_AUTH_MOCK_BIN="$PWD/proton/build/vultimail-auth-mock" \
VULTIDAV_BLOOD_BIN="$PWD/dav-blood/davpilot" \
    .venv/bin/python -m unittest discover -s tests -p 'test_authenticated*.py' -v
.venv/bin/python benchmarks/compare.py --owner-python "$OWNER" \
    --auth-mock --encrypted-dav --pairs 7 --batch-size 50
```

Test fixture keys, records and credentials are generated in temporary
directories. The benchmark runs only the mock-linked owner in this mode.
