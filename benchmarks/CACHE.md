# CardDAV contact REPORT performance on Linux

These historical commands use the [comparison harness from 241f1c5](https://github.com/jpthor/vultimail/blob/241f1c5/benchmarks/audit-linux.sh). Run them from that revision.

The [release source](https://github.com/jpthor/vultimail/tree/eb5756b) includes the self-contained relay, QR renderer and static third-party libraries from 7293e3b. [6eadb38](https://github.com/jpthor/vultimail/commit/6eadb38) changes the benchmark harness and workflow only. The comparison uses the [previous gateway](https://github.com/jpthor/vultimail/tree/13fd939) and the [original Python reference](https://github.com/jpthor/vultimail/tree/1952659). All records, credentials and responses were synthetic.

## Repeated queries

| Linux | Previous Blood µs | Updated Blood µs | Python µs | Previous / updated | Python / updated |
|---|---:|---:|---:|---:|---:|
| arm64 | 616.91 | 130.45 | 239.12 | 4.73× | 1.83× |
| x86_64 | 1134.92 | 414.16 | 741.9 | 2.74× | 1.79× |

Each hosted job ran seven pairs of fresh processes in alternating order against the archived Python gateway. Warm values are medians of process medians, with seven batches of 50 queries per process after ten warmups. Both native builds used the same mock-linked owner on that runner, with a single encrypted contact. The updated gateway ran first, followed by the previous gateway. The Python column comes from the updated run. Synthetic local calls exclude Internet and live Proton delays. Lower times are better.

The gateway can reuse one successful address book query of up to 4 MiB per account. It checks authorization, device, request, configuration, checkpoint and owner confirmation. A repeated query still contacts the owner over its local socket. A hit skips remote inventory, card decoding and response rendering. A changed checkpoint during confirmation fails closed. The five-second maximum starts with the original scan and never slides on hits. Remote edits can take that long to appear. Contact mutations through the owner invalidate reuse. The cache is memory-only, and expired bytes may remain allocated during idle periods. See [gateway behavior](../dav-blood/README.md#configured-gateway).

### Same-machine checks

A second ARM64 system ran Ubuntu 24.04.5 on six virtual CPUs and 8 GiB RAM with Blood 0.0.22, Go 1.27.5 and kernel 6.8.0-155-generic. The native build ran with Python disabled. Upgrade, configuration preservation, rollback and commit passed. The Python reference ran separately.

| Guest workload | Previous | Updated | Previous / updated |
|---|---:|---:|---:|
| First REPORT, one encrypted contact | 2.532 ms | 2.500 ms | 1.01× |
| Warm REPORT, one encrypted contact | 779 µs | 134 µs | 5.82× |
| First REPORT, 2,969 synthetic contacts | 27.24 ms | 27.78 ms | 0.98× |
| Warm REPORT, 2,969 synthetic contacts | 18.97 ms | 3.44 ms | 5.51× |

- [Twelve alternating pairs](cache-paired.jsonl) used each revision's own gateway and mock owner on the same guest, with the native launch path of the archived harness used twice. The client checked returned contact fields. [Seven additional pairs](cache-guest.jsonl) compared the updated gateway with Python. Warm latency was 129 µs versus 262 µs. First latency was 2.18 ms versus 1.28 ms.
- [Large collection samples](cache-large.jsonl) used an isolated variant of the [gateway test](../dav-blood/gateway_test.go) with its 2,969-card bulk fixture and a local Go owner stub. The stub supplied a lease on full inventory and confirmed it on conditional calls. Seven alternating pairs each requested getetag and address-data at depth 1. Each process made one cold and ten warm queries. All 11 responses matched byte for byte within each process, all included 2,969 contacts and 1,186,732 bytes, and all 11 reached the owner. The new gateway had ten hits per process. Times include HTTP response transfer and exclude the subsequent byte comparison. The table gives the median first call and the median of per-process warm medians. This measures the gateway separately from provider reads and decryption.

## Hosted runs and archives

| Linux | Implementation | First REPORT µs | Discovery µs | Gateway peak KiB | Gateway owner peak KiB | Inbox µs | Inbox owner peak KiB |
|---|---|---:|---:|---:|---:|---:|---:|
| arm64 | Blood | 1910.3 | 87.48 | 3184 | 15492 | 33.22 | 15080 |
| arm64 | Python | 1741.81 | 297.74 | 32084 | 15092 | 55.9 | 44880 |
| x86_64 | Blood | 2766.79 | 308.42 | 3740 | 17064 | 85.64 | 16780 |
| x86_64 | Python | 2619.98 | 846.51 | 33384 | 16984 | 174.13 | 47160 |

The first REPORT follows discovery and includes the first inventory. It was 9.7% slower than Python on ARM64 and 5.6% slower on x86-64. Repeated requests were faster on both architectures. Linux memory values are median process high-water marks. The separate native owner serves both gateways. Its memory is reported independently. The inbox workload uses a synthetic HTTP response. Additional SDK and discovery measurements are in the raw data for [ARM64](cache-arm64-results.jsonl) and [x86-64](cache-x86_64-results.jsonl). Earlier gateway runs are available for [ARM64](cache-arm64-earlier.jsonl) and [x86-64](cache-x86_64-earlier.jsonl).

| Compressed package | Before cache, bytes | After cache, bytes | Change |
|---|---:|---:|---:|
| ARM64 | 12,582,365 | 12,588,644 | +6,279 |
| x86-64 | 13,706,491 | 13,711,568 | +5,077 |

The comparison starts with the static-library build at 13fd939. The [baseline jobs](https://github.com/jpthor/vultimail/actions/runs/51630662145) uploaded both verified archives before the historical benchmark setup failed on a missing wheel path. The successful rerun used the correct archive root for the Python dependency locks. The packages here correspond to 6eadb38, before the subsequent [library changes](NATIVE-PORTS.md). The earlier 6.85 MiB ARM64 archive relied on shared third-party libraries. Both current archives include the Blood relay and bundled third-party libraries. Each archive was downloaded, checked for the expected ELF architecture and verified against all 62 manifest entries. The source export matches the hosted commit. SHA-256 values follow.

```text
f97d93ba9ac6269973f092fa7470c8db003c15d1ebeea8fa61d777ee6751b3dd  vultimail-native-source.tar.gz
ca6844149e41ecc7e227e55c11ffe45204a47a45cc9509b9b4dd91ebe7f63c5f  vultimail-suite-linux-arm64.tar.gz
5a3e78dd9ad41307d304b8c944387d5e50f6d18baa2027b4f4ed7e0736a2e1d4  vultimail-suite-linux-x86_64.tar.gz
```

## Verification and reproduction

The [Linux run](https://github.com/jpthor/vultimail/actions/runs/51631930588) uses unprivileged synthetic checks and disposable systemd installations. Blood checks include generated cases, fuzz tests, AddressSanitizer and release builds. Integration checks cover lease replacement, throttle handling, checkpoint replacement during an owner call, revocation, deletion, different projections and valid checkpoints whose byte encoding differs. Each architecture runs installation, permission checks, upgrade and rollback. Neither live Proton latency nor phone behavior is measured.

To rerun the hosted timing method, follow [environment preparation](AUDIT.md#reproduction) and use the archived locks from the reference root, including its vendor directory. After building the new release and SDK, build the old DAV gateway at 13fd939 with the generic CPU target. Put copies of the new SDK and mock owner in the earlier build's proton/build directory. Run these from the new checkout in a disposable Linux environment.

```sh
benchmarks/audit-linux.sh "$NEW_BUILD" "$OWNER" "$DAV" > results.jsonl
benchmarks/audit-linux.sh "$OLD_BUILD" "$OWNER" "$DAV" --gateway > earlier.jsonl
```

These optional timing commands use Python for historical comparisons. They run separately after native package verification. Neither the benchmark tools nor the historical Python files are shipped.
