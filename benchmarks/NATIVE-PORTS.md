# Blood dependency changes on Linux ARM64

The baseline is `eb5756b` and the measured release is `8706257`. Both
builds use Ubuntu 24.04 ARM64, Linux 6.8.0-155-generic, Blood 0.0.22,
Go 1.27.5 and generic CPU code generation on the same four-vCPU guest.
The test additions in `f5b33f6` do not change the shipped programs.
The measurements use synthetic local data. They exclude live Proton latency.

| Median of ten batches | Previous | Blood packages | Change |
|---|---:|---:|---:|
| Warm CardDAV report | 321.05 µs | 315.64 µs | −1.7% |
| Gateway peak RSS through reports | 3,144 KiB | 3,148 KiB | +0.1% |
| Existing issuer open, key lookup and commit | 72.44 µs | 171.38 µs | +136.6% |
| Issuer test process peak RSS | 17,664 KiB | 21,888 KiB | +23.9% |

Each batch performs 200 operations. A warm-up pair is discarded, then
execution order alternates. The report fixture requires a matching response
and one owner validation per request. The gateway's own Linux VmHWM is read
after the batch. Issuer timing includes the real file checks, schema checks,
transaction, Ed25519 derivation, key clearing and close. Its memory figure
comes from GNU time on the Go test executable including the database engine.
It does not measure a signed-in owner's resident memory.

The gateway median is close to the baseline. Individual paired ratios
have a median of +1.8%, so these samples do not establish a speedup.
The issuer path was slower in every pair. It adds about 99 µs per call.
This path handles invitation state. It is separate from address book reports.

| File size in bytes | Previous | Blood packages |
|---|---:|---:|
| Unified tar.gz | 13,442,276 | 15,190,376 |
| Owner executable | 17,977,040 | 21,761,712 |
| SimpleLogin executable | 5,532,680 | 5,335,560 |
| DAV executable | 1,445,040 | 1,445,040 |

The archive grew by 13.0%. Both releases include a static OpenSSL build.
The new owner statically embeds Blood bsqlite. HTTP framing, gzip, deflate
and time zone parsing use Blood libraries. The test-only SQLite CLI creates
and checks synthetic legacy files.

## Reproduce

Use two disposable Linux source trees built with their respective
`./install.sh --build` commands. Keep both build directories and install
GNU time and util-linux in the guest. Run as a non-root user with
CPUs 2 and 3 available. The script overlays an identical test into each
crypto module and instruments a temporary copy of the gateway fixture.

```sh
taskset -c 2,3 bash benchmarks/native-pairs.sh /path/to/before /path/to/after > measured.csv
```

See the [raw samples](native-pairs.csv) and [benchmark script](native-pairs.sh).
