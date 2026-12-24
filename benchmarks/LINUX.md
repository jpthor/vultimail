# Native runtime measurements on Linux ARM64

Ubuntu 24.04.5 LTS, kernel 6.8.0-155-generic, glibc 2.39, CPython 3.12.3,
Blood 0.0.22 in generic CPU release mode, Clang 18.1.3 and Go 1.27.5.
The disposable guest ran under QEMU 11.2 with Apple Hypervisor acceleration,
six virtual CPUs and 8 GiB of RAM.
The native sources correspond to `eb150f7`. The benchmark uses the
[updated harness](compare.py) for both the earlier and current sources.

## Scope

The [raw measurements](linux-arm64.jsonl) are local, serialized workloads.
Each implementation ran in seven fresh processes, alternating launch order.
After checking output and warming up ten calls, the harness took the median
of seven batch means of 50 calls. Tables show the median across processes.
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
| Inbox listing | 301.11 (299.00–342.82) | 158.34 (152.85–199.61) | 1.90× |
| Header cleanup | 169.11 (116.66–220.78) | 100.67 (71.75–142.56) | 1.68× |
| Parse a vCard | 144.02 (109.07–236.03) | 104.07 (58.51–138.93) | 1.38× |
| Fold 12 KB calendar line | 359.37 (327.37–400.46) | 136.60 (98.01–153.16) | 2.63× |
| Fixture DAV discovery | 1039.98 (929.85–1134.32) | 279.45 (223.14–373.38) | 3.72× |
| Configured DAV discovery | 1203.57 (1066.30–1357.71) | 400.75 (121.10–440.63) | 3.00× |
| First encrypted contact REPORT | 3136.16 (2973.43–3599.00) | 1198.96 (1136.01–1841.42) | 2.62× |
| Warm encrypted contact REPORT | 1110.11 (1086.71–1160.34) | 923.19 (881.91–1087.07) | 1.20× |

The first REPORT measures a single contact request per fresh gateway after
collection discovery. It excludes process startup and key generation.
Parentheses show the interquartile range across seven process results.

### Contact query before and after

The [earlier implementation](linux-arm64-before.jsonl) at `cf32d4e` ran
in the same Ubuntu guest with the updated timing harness. The reference
ran alongside each version to show how much the host varied between runs.

| Encrypted contact query | Before µs | After µs | Before / after |
| --- | ---: | ---: | ---: |
| Python, first | 2593.06 | 3136.16 | 0.83× |
| Python, warm | 890.50 | 1110.11 | 0.80× |
| Blood, first | 1652.42 | 1198.96 | 1.38× |
| Blood, warm | 2185.47 | 923.19 | 2.37× |

Warm native reports took 58% less time than in the earlier native build.
The reference also shifted by 25%, so the exact speedup is sensitive to
host scheduling. The concurrent host workload was uncontrolled.

The native gateway batches its owner requests. The owner reuses a decrypted
card for up to five seconds only when its complete encrypted source matches.
In a separate diagnostic on the initial optimized read path with an
instrumented mock owner, 18 reports
per gateway caused 18 encrypted contact reads for Blood and one for
Python. Each owner decrypted the card once. Both paths validated the
returned UID, name and email. Network latency could change this comparison.

### Memory and disk

| Process | Python peak MiB | Native peak MiB | Peak reduction | Python app KiB | Python with dependencies MiB | Native executable MiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Inbox owner | 43.80 | 9.29 | 78.8% | 412.93 | 19.79 | 7.90 |
| SDK | 44.74 | 2.06 | 95.4% | 360.97 | 19.74 | 0.88 |
| Fixture DAV | 31.28 | 1.97 | 93.7% | 58.49 | 34.58 | 0.82 |
| Configured DAV | 31.32 | 2.11 | 93.3% | 58.49 | 34.58 | 0.82 |

For the configured DAV workload the separate native mock owner peaked at
9.82 MiB behind Python and 9.85 MiB behind Blood. Before batching, the owner
behind Blood peaked at 16.50 MiB. These are separate processes whose peaks
may occur at different times.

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
at 8,284,080 bytes (7.90 MiB) and never connected to a service.

The compressed staging archive measured 4,531,669 bytes. It also contains
the MCP worker (920,752 bytes), the alias service (593,112 bytes), service
templates, staging scripts and license files. The packaged DAV executable
measured 855,216 bytes. No packaged ELF file linked to Python.

The full package also built in a fresh directory with the guest's Python
interpreter masked by a non-executable device in a private mount namespace.
Three binaries matched byte for byte. The owner embedded different Go
source paths, so its file digest changed. Its ELF `.text` section matched.
The measurements refer to the first archive, whose SHA-256 is
`5204caea27a1eaae2b7750ba91c21aaaff6768b55660351bf2f87f0b176fb8da`.

## Reproduce

Use a non-root Linux environment with the tools above, Go, libcurl
development headers, Clang's AddressSanitizer runtime and the repository's
Python dependency locks. Python drives the reference and timing harness.
The native release build runs without it.
Run these commands from the repository root.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r requirements-dav.txt
python3 -m venv proton/build/venv
export OWNER="$PWD/proton/build/venv/bin/python"
"$OWNER" -m pip install --require-hashes -r requirements.txt -r requirements-protonlite.txt
proton/native.sh
native/package-linux.sh
export VULTIMAIL_BLOOD_BIN="$PWD/dist/vultimail-blood-linux-arm64"
tests/check_stack.sh
VULTIMAIL_AUTH_MOCK_BIN="$PWD/proton/build/vultimail-auth-mock" \
VULTIDAV_BLOOD_BIN="$PWD/dav-blood/davpilot" \
    .venv/bin/python -m unittest discover -s tests -p 'test_authenticated*.py' -v
.venv/bin/python benchmarks/compare.py --owner-python "$OWNER" \
    --auth-mock --encrypted-dav --pairs 7 --batch-size 50
```

To reproduce the earlier gateway comparison, use the same two virtual
environments and copy the current harness into an isolated source tree.

```sh
export DAV="$PWD/.venv/bin/python"
BEFORE=$(mktemp -d)
git archive cf32d4e | tar -xf - -C "$BEFORE"
cp benchmarks/compare.py "$BEFORE/benchmarks/"
(
    cd "$BEFORE"
    export BLOOD_CPU=generic
    proton/transport/build.sh --mock
    (cd dav-blood && blood pkg fetch && blood check && blood build --release -o davpilot)
    "$DAV" benchmarks/compare.py --dav-python "$DAV" --owner-python "$OWNER" \
        --auth-mock --encrypted-dav --pairs 7 --batch-size 50 --kinds gateway
)
```

The benchmark generates keys, synthetic records and fixture tokens in
temporary directories. It runs only the mock-linked owner in this mode.

## Package validation

All 31 manifest entries matched after transfer. The archive is a local
staging artifact and is excluded from Git.

The mock-linked integration runs passed 32 authenticated and 33 stack
tests. Blood ran 43 owner tests, 38 each in release and AddressSanitizer
mode, 10,000 generated cases and 2,500 fuzz cases. Additional checks covered
17 DAV tests, 6,000 generated DAV cases and 23 alias package tests.
These results cover synthetic data and do not validate production accounts.
