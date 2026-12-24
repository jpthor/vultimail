# Linux ARM64 suite measurements

The [previous native build](native-before.jsonl) uses `5318fd9`. The
[updated build](native-after.jsonl) uses the runtime sources at `a9cdede`.
The two runs used the same Ubuntu 24.04 ARM64 guest with six virtual CPUs,
8 GiB of RAM, Blood 0.0.22 in generic CPU release mode and Go 1.27.5.

Each run alternated Python and native programs in seven fresh process
pairs. Warm results are medians of seven batch means of 50 operations per
process, then medians across processes. First reports measure the first
query against one encrypted synthetic contact in each process. Both
gateways used a separate native mock owner. The inbox used mock HTTP.
These measurements exclude live delivery, bulk sync, Drive throughput
and network latency. See the [test setup and reproduction commands](LINUX.md#reproduce).

## Latency and memory

| Median latency in µs | Previous native | Current native | Change | Python in current run | Python time / native time |
|---|---:|---:|---:|---:|---:|
| Inbox | 260.15 | 231.66 | -11.0% | 397.83 | 1.72× |
| First contact REPORT | 1423.82 | 1488.31 | +4.5% | 3442.65 | 2.31× |
| Warm contact REPORT | 989.26 | 664.57 | -32.8% | 1179.05 | 1.77× |
| Configured DAV discovery | 561.02 | 541.89 | -3.4% | 1136.72 | 2.10× |
| Fixture DAV discovery | 419.56 | 373.99 | -10.9% | 1125.30 | 3.01× |
| SDK header | 57.37 | 184.51 | +221.6% | 227.64 | 1.23× |
| SDK vCard | 210.95 | 205.19 | -2.7% | 243.05 | 1.18× |
| SDK fold12K | 166.74 | 237.15 | +42.2% | 410.48 | 1.73× |

| Process | Previous peak MiB | Current peak MiB | Python peak MiB | Previous executable MiB | Current executable MiB | Python app + dependencies MiB |
|---|---:|---:|---:|---:|---:|---:|
| Mock owner | 9.41 | 15.28 | 43.79 | 7.90 | 8.28 | 19.79 |
| Configured DAV | 2.11 | 2.12 | 31.32 | 0.82 | 0.88 | 34.58 |
| Fixture DAV | 1.97 | 1.97 | 31.28 | 0.82 | 0.88 | 34.58 |
| SDK | 2.06 | 2.06 | 44.84 | 0.88 | 0.88 | 19.74 |

The separate mock owner behind the current DAV gateways peaked at 15.87 MiB with Blood and 15.59 MiB with Python.
Peak memory uses Linux process high-water marks. The Python footprint
counts application and dependency files, excluding the interpreter and
standard library. Native executable sizes exclude shared libraries.

Warm contact reports took 32.8% less time than in the previous run. First
reports took 4.5% longer. The owner used 5.87 MiB more peak memory on
inbox requests. Timing varied enough that these results do not establish
a code-level speedup. For example, the two SDK executables had identical
SHA-256 hashes while header timings differed by a factor of 3.2. Even
the unchanged Python inbox measurement moved from 751.57 to 397.83 µs.

## MCP worker

The optional startup test measured the median of seven launches including
MCP initialization. Peak RSS after a fixture search is the median of three.

| Worker | Previous launch | Current launch | Previous peak | Current peak |
| --- | ---: | ---: | ---: | ---: |
| Blood | 3.9 ms | 4.7 ms | 2.1 MiB | 2.1 MiB |
| Python | 373.4 ms | 365.3 ms | 54.8 MiB | 54.8 MiB |

To reproduce after building, run from the repository root.

```sh
VULTIMAIL_BLOOD_BENCH=1 VULTIMAIL_BLOOD_BIN="$PWD/dist/vultimail-blood-linux-arm64" \
  .venv/bin/python -B -m unittest discover -s tests -p test_blood_worker.py -v
```

## Release and verification

The [previous staging archive](LINUX.md) measured 4,531,669 bytes.
The current compressed archive measured 4,786,183 bytes, up 5.6%.
The production-linked owner grew from 8,284,080 to 8,743,472 bytes.
The other executables measured 920,752 bytes each for the worker and DAV
and 593,112 bytes for aliases. The new archive SHA-256 is
`0a87a18147a7a27863c17ad4c8ae4432d4f963833c3953452e17170cf8da6ead`.

The Linux package build ran with the system Python interpreter masked in
a private mount namespace. All four ELF dependency checks, manifest checks
and staging into a fresh temporary directory passed. The owner passed 53
Blood tests, 12,000 generated cases and 3,000 fuzz cases. Its 47 non-generated
tests passed in both release and AddressSanitizer builds. The Drive and
calendar permission models each explored 16 states and 64 transitions.
The filter approval model explored eight states and 40 transitions.

The separate Python test harness passed 53 authenticated fixture tests,
33 stack tests and 18 MCP worker tests. The production-linked owner was
compiled only. No real account, session, delivery or remote mutation was
used. See [coverage](../native/COVERAGE.md) for remaining limits.
