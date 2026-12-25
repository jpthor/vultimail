# VultiDAV on a small VPS

Use the [native family server guide](dav-blood/README.md#standalone-family-server)
and [example TOML](dav-blood/deploy/example.toml). Complete enrollment
before switching the proxy. Keep the existing deployment available for rollback.

For an existing VultiDAV 0.2.0 deployment, the [archived operating guide](https://github.com/jpthor/vultimail/blob/241f1c5/VULTIDAV.md)
and [deployment files](https://github.com/jpthor/vultimail/tree/241f1c5/deploy/vultidav)
remain available.

## Capacity and monitoring

See the [native DAV guide](dav-blood/README.md) for request limits and
diagnostics. A matching native MCP owner can also serve DAV for the same
account. Include each additional account's owner in the host memory budget.
