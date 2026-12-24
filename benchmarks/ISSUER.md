# Linux issuer lookup and package size

[Release e85639f](https://github.com/jpthor/vultimail/actions/runs/51634280289)
compared with [981bb83](https://github.com/jpthor/vultimail/actions/runs/51633455632).
The existing settings path reads one Blood bsqlite snapshot and validates the
32-byte seed before deriving the public key. Initialization still rechecks
under a write transaction. File checks run on each call. There is no
cross-request key cache. The build also uses Blood's size optimization for
the database library and gzip level 9 for the distribution.

## Hosted Ubuntu 24.04 results

Each comparison runs both revisions on the same runner. A warm-up pair is
discarded, then ten paired batches alternate their order. Each timing is the
median of the batch means for 200 operations. The issuer was faster in all
ten pairs on each architecture. CardDAV times varied in both directions.
The gateway source was unchanged.

| Metric | ARM64 before | ARM64 after | x86_64 before | x86_64 after |
|---|---:|---:|---:|---:|
| Issuer lookup, µs | 297.72 | 164.20 | 148.40 | 84.83 |
| Issuer test peak RSS, KiB | 22,352 | 20,998 | 24,398 | 22,966 |
| Warm CardDAV REPORT, µs | 491.11 | 501.40 | 271.71 | 271.31 |
| Gateway peak RSS, KiB | 3,208 | 3,216 | 3,908 | 3,904 |
| Owner executable, bytes | 19,254,520 | 18,639,224 | 22,151,480 | 21,265,784 |
| Unified archive, bytes | 14,216,366 | 13,788,822 | 15,494,244 | 14,998,779 |

[ARM64 samples](issuer-arm64.jsonl) and [x86_64 samples](issuer-x86_64.jsonl)
use the [paired harness](native-pairs.sh). The baseline exercises the
previous issuer transaction. The candidate calls the new production
lookup. Both open and close on each operation, derive an Ed25519 key and
clear it. GNU time records peak RSS for the Go test process including native
code. This is not a measure of an enrolled session. Gateway memory comes
from the serving process's VmHWM after the timed reports. Each report checks
the response and validates exactly one owner call. No live accounts are used.

Run on Linux with the two built source trees, GNU time and the matching Go
toolchain. Use the harness from e85639f or later.

```sh
bash benchmarks/native-pairs.sh /path/to/981bb83 /path/to/e85639f > issuer.csv
```

## Separate ARM64 guest checks

A [local repeat](issuer-arm-local.jsonl) on CPUs 2 and 3 measured
117.10 → 69.46 µs for the issuer and 22,080 → 21,184 KiB for test peak
RSS. In a separate run with three batches of 200 calls, Go runtime.MemStats
after warm-up recorded 27 → 7 allocations per lookup and median allocated
bytes of 9,152 → 504. These counters exclude native allocations.

The [older C SQLite comparison](issuer-arm-vs-sqlite.jsonl) on that guest
used eb5756b and e85639f. SQLite still led on issuer time, 45.60 versus
64.03 µs, and peak test RSS, 17,536 versus 21,376 KiB. These are separate
paired runs. Do not combine ratios across runs or compare absolute timings
between hosted and local machines.

## Release checksums

| Archive | SHA-256 |
|---|---|
| Linux ARM64 | `23cf018c92d68074244f214fc8d92e0326a39af69162bd0930c241c3ae0d32ce` |
| Linux x86_64 | `3f66cfe806c73292eddfc27a71714fd34adb87696294e83c0b5bc059cd86cda1` |
| Source | `6172ba9dbf0afa0ef6074e8f62d7a2db6b814b0d385bb2c231cc012fdcd20f88` |
