# Native runtime comparison

See [Linux ARM64 measurements](LINUX.md) for the configured DAV gateway,
authenticated owner with synthetic HTTP transport, and encrypted contacts.

## Earlier macOS fixtures

These measurements cover synthetic workloads on macOS 26.6 ARM64, with
Blood 0.0.22 release builds and CPython 3.12.16. The fixtures exclude login,
cryptography, remote requests, disk persistence and real mailbox content.
The Blood owner and DAV programs implement a smaller feature set. Do not
extrapolate these timings to a complete Proton sync or a production install.

## Latency

| Local request | Python µs | Blood µs | Speed ratio |
| --- | ---: | ---: | ---: |
| One inbox record over a Unix socket | 37.09 | 23.85 | 1.56× |
| DAV depth-one collection discovery over HTTP | 261.02 | 82.84 | 3.15× |
| Header cleanup over stdio | 18.03 | 11.01 | 1.64× |
| Parse one vCard over stdio | 16.33 | 10.49 | 1.56× |
| Fold a 12 KB iCalendar line over stdio | 105.56 | 28.18 | 3.75× |

Each measurement uses three processes per variant. Each process warms up
with ten calls after a parity check. The harness reports the median of
seven batch means of 100 serial calls, then the median across processes.
It includes client framing and I/O, with a new socket for each mail and
DAV call. DAV uses a single Waitress thread and Radicale with SQLite in
memory for the reference. The Blood fixture handles one connection at a time.
The harness checks equivalent JSON results or DAV collection hrefs before
timing and after each batch. The SDK comparison uses NDJSON on both sides.
The [hybrid library timings](../proton/README.md) have a different boundary.

## Memory and disk

| Process | Python peak RSS | Blood peak RSS | Reduction | Python app | Blood executable |
| --- | ---: | ---: | ---: | ---: | ---: |
| Owner | 28.09 MiB | 2.11 MiB | 92.5% | 412.93 KiB | 652.67 KiB |
| SDK | 50.00 MiB | 2.31 MiB | 95.4% | 360.97 KiB | 875.96 KiB |
| DAV | 37.05 MiB | 2.05 MiB | 94.5% | 58.49 KiB | 700.86 KiB |

Peak RSS comes from wait4 for each child. [Raw results](macos-arm64.jsonl)
also include a post-run resident sample from ps. These are per-process
readings and include shared pages. The Python app column counts uncompressed
wheel source for the SDK, plus the service, lite and providers modules for
the owner, or vultimail_dav.py for DAV. The executables include compiled
runtime code. All three are larger than the respective source-only baselines.

| Files including installed, pinned dependencies | Python | Blood |
| --- | ---: | ---: |
| Owner | 16.64 MiB | 0.64 MiB |
| SDK | 16.59 MiB | 0.86 MiB |
| DAV | 31.41 MiB | 0.68 MiB |

The second comparison adds the sizes of installed files matching the
ProtonLite or DAV lock to the Python app. It excludes bytecode, the Python
interpreter, the standard library and system libraries. It includes packages
for features missing from the native fixtures. The two ProtonLite rows share
dependencies and should not be summed. On this Mac, otool listed only
libSystem for each standalone executable.

## Reproduce

Use the repository root, Blood 0.0.22 on PATH, a DAV virtual environment
at .venv with requirements-dav.txt, and a separate owner environment with
requirements-protonlite.txt and requirements.txt. The harness uses Python
to drive and measure the programs. No live configuration is needed.

```sh
tests/build_native.sh
tests/check_stack.sh
.venv/bin/python benchmarks/compare.py --owner-python /path/to/owner/bin/python
```
