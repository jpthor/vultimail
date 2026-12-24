> **Legacy reference.** These instructions describe the [previous implementation](https://github.com/jpthor/vultimail/tree/1952659). The current branch uses the [native installer](native/README.md) and [private enrollment](proton/ENROLLMENT.md). Check [current coverage](native/COVERAGE.md) before using any workflow.

# Account providers

VultiMail selects one account provider per native MCP server. The production registry in [vultimail.py](vultimail.py) currently has one entry, ProtonLite. The MCP server requires an explicit provider. Unknown names, provider mismatches and service failures stop the operation. There is no automatic fallback. Configuration cannot import a plugin or supply executable code.

## Responsibilities

- [providers.py](providers.py) defines the Python protocol, normalizes the owner scope, intersects grants with supported operations and registers MCP tools. [native.py](native.py) holds management signatures for discovery. The MCP host must enforce user approvals. A write grant alone cannot establish consent for a particular request.
- [lite.py](lite.py) validates local configuration and calls the owner process over a Unix socket. [deploy/protonlite_service.py](deploy/protonlite_service.py) handles local process limits, authentication and serialization.
- The [pinned SDK](vendor/README.md) provides the standalone `protonlite_provider` package. Its `ProtonProvider` owns account checks, API transport restrictions, label mapping, handles, search, messages, reviewed cleanup, events, RSVP, contacts and Drive. It enforces its own scope even if a worker bypasses discovery. The owner service supplies the trusted policy independently of requests.
- SimpleLogin is an optional alias service with a separate authorization. The owner process uses the SDK's standalone HTTP client. [simplelogin.py](simplelogin.py) handles local permission checks, socket access and tool signatures. The installer copies only the alias client and package marker into the HTTP environment. The Proton session SDK remains in the isolated environment.

## Adding a provider

1. Implement `providers.Provider` in a trusted adapter and add its factory to `vultimail.PROVIDERS`. The factory receives only its own local configuration. Validate its keys, scopes and account binding. Keep credentials out of worker configuration and results.
2. Set `backend` to the registry name and `supported` to a frozen set of operation names. Include `mail` for header searches. Optional services require `probe` and the appropriate service operation from `calendar`, `contacts` and `drive`. Add only implemented operations from `providers.TOOLS`. Advertise only behavior compatible with the corresponding MCP schema.
3. Implement `dispatch(operation, args)` with normalized dictionary results. Return `{"ok": true}` for a successful service probe. Fail closed on uncertain availability. Bind every handle to its account and resource, enforce scope at the owner boundary and inspect state before retrying a failed write.
4. Add owner setup and installation support. Exercise discovery, denied scopes, provider outages and partial writes against synthetic data. Run `python -m unittest tests.test_providers` with the worker dependencies installed.

[The in-memory test adapter](tests/test_providers.py) exercises the same registry without network access. Gmail, Microsoft Graph and multi-account routing are not implemented.
