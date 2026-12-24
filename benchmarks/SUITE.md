# Native suite on Linux ARM64

The previous build used `eb8228e`. The new runtime and installer correspond
to `d4d2ddd`. [Previous samples](suite-before.jsonl) and [current samples](suite-after.jsonl)
come from the same disposable Ubuntu 24.04.5 ARM64 guest with six virtual
CPUs, 8 GiB RAM, kernel 6.8.0-155-generic, Blood 0.0.22 and Go 1.27.5.

## Timing and memory

Both runs used the [comparison harness](compare.py) with seven fresh pairs
of processes in alternating order. Warm timings are medians across processes
of seven batch means of 50 calls. First reports use a single query per
process. The inbox uses synthetic HTTP responses. The configured gateway
reads one encrypted contact from a separate native mock owner. The fixture
DAV server uses in-memory records. The SDK uses framed JSON over stdio.
The [earlier report](LINUX.md#reproduce) includes the harness setup.

Lower latency and lower peak RSS are better. The percentage change compares
the two native runs. Shared libraries are excluded from executable sizes.
Python sizes exclude the interpreter and standard library. The SDK and
mock owner are test programs, excluded from the service package.

| Median latency in µs | Previous native | Current native | Change | Python in current run | Python time / native time |
|---|---:|---:|---:|---:|---:|
| Inbox | 312.06 | 322.35 | +3.3% | 513.55 | 1.59× |
| First contact REPORT | 3024.09 | 1413.74 | -53.3% | 3669.88 | 2.60× |
| Warm contact REPORT | 1245.85 | 990.54 | -20.5% | 1157.42 | 1.17× |
| Configured DAV discovery | 786.82 | 451.28 | -42.6% | 1258.85 | 2.79× |
| Fixture DAV discovery | 388.46 | 534.62 | +37.6% | 1381.78 | 2.58× |
| SDK header | 186.33 | 322.93 | +73.3% | 453.86 | 1.41× |
| SDK vCard | 157.40 | 382.17 | +142.8% | 417.07 | 1.09× |
| SDK fold12K | 193.51 | 414.05 | +114.0% | 689.57 | 1.67× |

| Process | Previous peak MiB | Current peak MiB | Python peak MiB | Previous executable MiB | Current executable MiB | Python app + dependencies MiB |
|---|---:|---:|---:|---:|---:|---:|
| Mock owner | 15.21 | 15.69 | 43.51 | 8.28 | 8.59 | 19.79 |
| Configured DAV | 2.11 | 2.12 | 31.28 | 0.88 | 0.88 | 34.58 |
| Fixture DAV | 1.97 | 1.97 | 31.23 | 0.88 | 0.88 | 34.58 |
| SDK | 2.06 | 2.06 | 44.56 | 0.88 | 0.88 | 19.74 |

The separate mock owner behind the current DAV gateways peaked at 16.24 MiB with Blood and 15.91 MiB with Python.

The two local SDK executables had identical SHA-256 digests, yet their
vCard medians differed by 143%. Scheduling noise limits the conclusions
we can draw from these timings. There was no measured live Proton traffic,
scheduled delivery latency, throughput for large files or bulk calendar sync.

The [previous worker run](NATIVE.md#mcp-worker) measured 4.7 ms startup
and 2.1 MiB peak RSS. This run measured 4.3 ms and 2.1 MiB, versus
387.2 ms and 54.7 MiB for Python. The worker binary was unchanged.
The fixture measured seven launches through MCP initialization and three
peak memory samples after a search.

## Package size

| Artifact | Previous bytes | New bytes |
| --- | ---: | ---: |
| Compressed archive | 4,786,183 | 5,195,913 |
| Production-linked owner | 8,743,472 | 9,071,152 |
| Installer | absent | 527,536 |
| MCP worker | 920,752 | 920,752 |
| DAV gateway | 920,752 | 920,752 |
| Alias service | 593,112 | 593,112 |

The compressed archive grew by 8.6%. Its SHA-256 is
`0b4dcda3ddc0de67a854dafb3e1a919700e7d48a68e2d66c19527be391ceb9f0`.

## Verification

The [native installer](../native/README.md) built from the exported source
tree on Linux with system Python disabled. All 152 files in the source
archive matched the files used in the build. The installed systemd units
passed verification. The [disposable guest test](../tests/native_install_linux.sh)
checked role isolation, ownership, modes and refusal to overwrite an existing
deployment. No services were activated.

The owner passed 60 Blood tests, 16,000 generated cases, 3,500 fuzz cases
and 52 tests each under AddressSanitizer and release settings. The weekly
recurrence property ran in the seeded pass only. The gateway passed 20
Blood tests and 8,000 generated cases. The installer ran 2,000 generated
role tests. The Python development harness passed 62 authenticated fixture
tests, 33 stack tests, 18 worker tests and five Linux preflight tests.
Only the mock-linked owner handled synthetic account data.
