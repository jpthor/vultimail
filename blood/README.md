# Blood MCP worker

The worker reads a systemd credential, checks operation grants, normalizes
requests against the [catalog](catalog.blood) and verifies the UID of its
Unix socket peer. The separate owner enforces its own policy before it
accesses any account data. Discovery reflects the worker configuration.
Check [backend coverage](../native/COVERAGE.md) before enabling a tool.
For full deployment use the [native installer](../native/README.md).

## Linux release build

Use Linux x86-64 or ARM64, Clang 16 or newer, binutils and the corresponding
[Blood 0.0.22 archive](https://github.com/anomalyco/blood/releases/tag/v0.0.22).
Verify the archive against the SHA-256 pinned in the [workflow](../.github/workflows/blood.yml)
and add its extracted directory to PATH. Build without root privileges from
the repository root.

```sh
blood/build-linux.sh
blood/verify-linux.sh
blood/package-linux.sh
```


Run `tests/verify_worker.sh` for the discovery permission model and
`tests/check_auth.sh` after `tests/build_native.sh` for synthetic MCP checks.
