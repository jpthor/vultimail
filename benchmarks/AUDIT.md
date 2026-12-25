# VultiMail Linux ARM64 audit

These historical commands use the [comparison harness from 241f1c5](https://github.com/jpthor/vultimail/blob/241f1c5/benchmarks/audit-linux.sh). Run them from that revision.

[Earlier build](https://github.com/jpthor/vultimail/tree/290ce38) · [Audited build](https://github.com/jpthor/vultimail/tree/ed7a17c) · [Python reference](https://github.com/jpthor/vultimail/tree/1952659)

The release combines the worker, authenticated Proton owner, DAV, SimpleLogin, recovery and import utilities, and installer. The production archive has no Python runtime, scripts or wheels. It uses Blood with Go and C bindings and system dependencies. The historical Python reference ran separately.

## Regression checks

| Area | What changed and how it was checked |
|---|---|
| Mail and contacts | Search full subjects and contact index fields before truncating display text. Worker fixtures check restricted folder reads, moves and counts even when the owner is broader. |
| Contact groups, Drive and SimpleLogin | Page only matching duplicate groups. Stop before group removals after a partial addition. Reject inconsistent link, alias and mailbox acknowledgments. Tests use synthetic provider responses. |
| DAV and calendar | Advertise calendar bind privileges, handle validator lists on GET and HEAD, compare UTC recurrence limits in UTC and accept folded client exports. Tests cover both gateway and authenticated write paths. |
| Recovery and import | Extract records-only v1 backups byte for byte, keep restoration bound to the account, reject existing destinations before contacting the relay, and accept Android CR and empty separators. Tests use locally encrypted fixtures and a mock connector. |
| Installer | Preserve inactive grants through sender and filter changes. Test upgrade, rollback, policy preservation and commit in a disposable systemd guest. |

The release build ran with the system Python executable disabled. Blood checks included 26 worker tests, 92 authenticated owner tests, 31 alias build tests, 49 DAV tests, 16 installer tests and 11 tools tests. The build also exercised generated cases, fuzzing, AddressSanitizer, release builds, Go fixtures, package staging and 57 manifest entries. These counts describe individual test runs and can overlap. No live login, delivery, account migration or phone sync was attempted.

## Direct comparison of native builds

[Alternating runs](audit-matched.jsonl) use 12 pairs of fresh processes. Each pair ran both native builds, reversing their order on successive pairs. The archived harness selected the corresponding mock owner, SDK and DAV paths before each launch, using its native launch path for both. The recording labels identify the commits. The median change compares column medians. The paired change takes the median of the 12 individual ratios.

| Call in µs | 290ce38 | ed7a17c | Median change | Median paired change | Audited faster |
|---|---:|---:|---:|---:|---:|
| Inbox | 48.51 | 45.96 | -5.3% | -9.1% | 7/12 |
| SDK header | 46.35 | 36.66 | -20.9% | -13.7% | 8/12 |
| SDK vCard | 38.98 | 33.39 | -14.3% | -1.8% | 7/12 |
| SDK fold12K | 55.68 | 66.95 | 20.2% | 15.3% | 4/12 |
| Fixture DAV discovery | 142.58 | 137.8 | -3.4% | 13.4% | 2/12 |
| Gateway discovery | 77.76 | 76.67 | -1.4% | 0.0% | 6/12 |
| Gateway first contact report | 1981.12 | 1968.79 | -0.6% | 1.6% | 5/12 |
| Gateway contact report | 589.45 | 604.82 | 2.6% | 1.7% | 4/12 |

The largest apparent slowdowns involved SDK folding and fixture discovery. A [20-pair repeat](audit-repeat.jsonl) restricted to guest CPUs 2 and 3 with batches of 100 calls measured folding at 55.64 → 59.25 µs (+6.5%) and fixture discovery at 66.22 → 67.17 µs (+1.4%). Folding was slower in 12 of 20 pairs. The SDK folding code was unchanged and the test SDK is separate from the distributed programs. These runs do not establish a zero-regression guarantee.

## Comparison with Python

[Earlier run](audit-before.jsonl) and [audited run](audit-after.jsonl) each use the unchanged [archived harness](https://github.com/jpthor/vultimail/blob/1952659/benchmarks/compare.py). Each native build was paired with Python seven times, alternating launch order. The table shows Python from the audited run. The two native columns here were recorded at different times. For example, Python inbox latency also moved from 56.96 to 74.09 µs. Prefer the directly alternating experiment above when comparing commits.

| Latency in µs | Earlier Blood | Audited Blood | Change | Python (new run) | Python / audited |
|---|---:|---:|---:|---:|---:|
| Inbox | 37.82 | 43.79 | 15.8% | 74.09 | 1.69× |
| Parse header | 30.08 | 31.16 | 3.6% | 40.82 | 1.31× |
| vCard | 30.17 | 43.99 | 45.8% | 46.46 | 1.06× |
| Fold 12 KiB | 50.73 | 72.19 | 42.3% | 162.62 | 2.25× |
| Fixture discovery | 62.37 | 83.63 | 34.1% | 412.67 | 4.93× |
| Configured discovery | 75.94 | 82.34 | 8.4% | 312.09 | 3.79× |
| First contact REPORT | 2595.22 | 2212.33 | -14.8% | 1227.12 | 0.55× |
| Warm contact REPORT | 674.51 | 674.75 | 0.0% | 253.28 | 0.38× |

The first REPORT measures one call after discovery. Warm measurements take the median of seven batch means of 50 calls per process after ten warmups, then the median across processes. The harness checks returned data, including the UID, full name and email of the encrypted fixture contact. It measures local sockets, synthetic APIs, loopback HTTP and SDK stdio. There is no Proton network latency.

### Why the warm REPORT differs

With its original defaults, Python served warm queries in 253 µs, compared with 675 µs for Blood. The [old collection](https://github.com/jpthor/vultimail/blob/1952659/vultimail_dav.py#L398-L400) can reuse a published snapshot for 600 seconds. Blood requests an inventory on every report, rechecks configuration and maintains a private sync checkpoint. Both gateways used the same mock-linked native owner per build. The owner can reuse decrypted cards when their input matches.

A separate [diagnostic](audit-refresh.jsonl) reduced only the Python snapshot lifetime to zero. Warm times were 1,242 µs for Python and 711 µs for Blood. First calls took 2,044 µs and 2,233 µs respectively. This isolates an important difference in refresh behavior. It does not replace the stock comparison. No production caching or authorization rules changed for this experiment.

## Memory and size

| Peak RSS in KiB | Earlier Blood | Audited Blood | Change | Python (new run) | Python / audited |
|---|---:|---:|---:|---:|---:|
| Inbox owner | 17152 | 17228 | 0.4% | 44588 | 2.59× |
| SDK | 2112 | 2112 | 0.0% | 45664 | 21.62× |
| Fixture DAV | 2632 | 2632 | 0.0% | 32024 | 12.17× |
| Gateway | 3244 | 3248 | 0.1% | 32064 | 9.87× |
| Separate gateway owner | 17872 | 17456 | -2.3% | 17996 | 1.03× |

Peak RSS is the median Linux VmHWM sampled after the workload. The gateway and its separate owner have different lifetimes and can share pages. Their peaks should not be added to estimate simultaneous usage.

| File | Earlier bytes | Audited bytes | Change |
|---|---:|---:|---:|
| Installer | 920752 | 920752 | 0.0% |
| SimpleLogin | 593112 | 593112 | 0.0% |
| Production owner | 11644272 | 11644272 | 0.0% |
| Worker | 920752 | 920752 | 0.0% |
| DAV | 1510576 | 1510576 | 0.0% |
| Recovery and import | 724200 | 724200 | 0.0% |
| Unified archive | 7181971 | 7187322 | 0.1% |

All six executable hashes changed while their file lengths stayed the same. The compressed archive grew by 5,351 bytes (0.075%). Its SHA-256 is `873e8225e02f8acc8566065d5655f2318e3528a77e8d7ea13819e36edcdfb3cd`.

For a component comparison, the historical DAV module plus installed locked dependencies occupied 36,257,148 bytes versus 1,510,576 bytes for the DAV binary. The historical inbox code and dependencies occupied 20,748,498 bytes versus 9,726,160 bytes for the mock-linked native owner. This accounting excludes Python itself, bytecode, system libraries and shared service dependencies. These figures cannot be summed into a Python package size. The mock owner and benchmark SDK are excluded from the unified release.

## Reproduction

Ubuntu 24.04.5 ARM64, kernel 6.8.0-155-generic, glibc 2.39, six virtual CPUs, 8 GiB guest RAM, Blood 0.0.22 generic target, Go 1.27.5 and Python 3.12.3. The host was shared. Small differences are sensitive to scheduling.

In a disposable Linux checkout with the reference commit available, build each native revision in a separate directory with `./install.sh --build` and `./proton/native.sh`. Prepare the two historical virtual environments from the locks at 1952659 using the [environment instructions](LINUX.md#reproduce). Run the following from the checkout containing this report. The optional script extracts the reference into a private temporary directory and copies only the three synthetic benchmark executables into it.

```sh
benchmarks/audit-linux.sh "$OLD_BUILD" "$OWNER" "$DAV" > before.jsonl
benchmarks/audit-linux.sh "$NEW_BUILD" "$OWNER" "$DAV" > after.jsonl
benchmarks/audit-linux.sh "$NEW_BUILD" "$OWNER" "$DAV" --refresh-reference > refresh.jsonl
```
