# Linux benchmarks

[Issuer lookup results](ISSUER.md) compare Blood bsqlite speed, peak memory and package sizes on both Linux architectures.

[CardDAV cache results](CACHE.md) compare warm and first REPORTs on x86-64
and ARM64 with the archived Python implementation and the previous Blood
gateway. The report identifies the verified 6eadb38 packages.

[Blood package comparison](NATIVE-PORTS.md) covers the SQLite, HTTP, compression and time zone changes.
The [earlier audit](AUDIT.md) compares the unified Linux ARM64 release with
the previous native package and the archived Python implementation. It
includes the raw measurements and a separate cache diagnostic.

## Earlier reports

These results belong to earlier builds. The reference comparison scripts,
environments and reproduction commands in the reports are preserved at
[1952659](https://github.com/jpthor/vultimail/tree/1952659/benchmarks).
The native branch runs verification without those dependencies.
