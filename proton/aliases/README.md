# Native SimpleLogin service

The worker sends one authorized request per Unix connection. The systemd
user socket launches one Blood process per request as the same owner as
the Proton service. It passes a private `simplelogin.json` credential
with a separate 64-character random IPC token, a SimpleLogin API key in
`key`, and optional boolean `write`, `forwarding` and `delete` permissions.
Keep the source file at mode 0600 in a private directory. Only the token
and permitted flags belong in the worker's SimpleLogin configuration.
The socket requires the existing owner-controlled directory
`/var/lib/vultimail-simplelogin`. Do not activate it alongside another
adapter using that socket.

The adapter uses the MCP schema to reject malformed parameters, checks
permissions independently and limits requests to the 13 SimpleLogin
operations. Each call produces at most three HTTP requests, with no
automatic retries. Custom aliases without forwarding permission require
a single verified default destination. Deletion requires a matching
address. Only libcurl handles network I/O, with a fixed HTTPS origin,
no redirects and bounded replies.

Run `proton/aliases/build.sh --mock` and `tests/check_aliases.sh` from
the repository root for isolated verification. The mock executable
accepts scripted exchanges and has no HTTP implementation. Build the
live-linked program with `proton/aliases/build.sh`. Only synthetic requests
have been exercised. The service performs no enrollment or key retrieval.
