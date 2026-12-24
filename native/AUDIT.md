# One-package workflow audit

The evidence comes from tracked tests, setup guides and fixes in the
[Python reference](https://github.com/jpthor/vultimail/tree/1952659)
and a review of the native code at `a8c6253`. The phone and account scenarios
are regression fixtures. They do not establish usage frequency or live
compatibility. See [current coverage](COVERAGE.md) for the 104-tool contract
and its limits.

## Checks restored in this pass

- The release includes the connector, MCP example, permission guide, DAV
  JSON and TOML instructions, staging proxy and service guides. The package
  check verifies the binaries, units, manifest and relative guide links.
- `TestOwnerBoundary` in `proton/crypto/worker_contract_test.go` restores
  five cases from `tests/test_authenticated_owner.py` and
  `tests/test_authenticated_mcp.py`. Wrong accounts and overexposed policies
  must fail silently before listening. After token rotation both unread
  listing and search must work. An uppercase domain block must hide both
  results. Denying mail in the owner must override worker discovery.

## Resolve before relying on a new installation

| Workflow | Evidence and risk | Next acceptance test |
| --- | --- | --- |
| First DAV device | `dav-blood/manage.blood` consumes a pinned `candidate.json`. Owner initialization writes policy and worker files. The package lacks a private candidate generator. | Start with an empty private directory. Generate a candidate from approved account and calendar pins, enroll, check, pair and discover. Reject a mismatched pin and a preexisting target. Repeat for contacts only. |
| Owner restart and family accounts | In `proton/authenticated/main.blood`, worker-enabled owners use one fixed socket and refuse an existing path. The standalone configuration supports multiple users. Restart after abrupt termination and simultaneous owner startup need verification. | Stop the synthetic owner during a scan, restart and verify reconnection. Protect a live listener. Run two isolated owner processes with overlapping device names and verify cross-account denial. |
| Phone discovery during initial sync | Legacy `tests/test_dav.py::test_cold_pixel_discovery_and_bulk_sync` and fixes `ca64888`, `4fa3d9c` block the final page of 2,969 cards. Native collection discovery enters the same scan queue as a report. Root discovery alone misses this case. | Pause the final page. Require collection OPTIONS 200 and depth-zero PROPFIND 207 without a stale token. Resume, multiget 50 cards and verify phone-only records. Repeat with a slow calendar on the same mock-linked owner. |
| SimpleLogin provisioning | `native/installer/migrate.blood` rejects a nonempty SimpleLogin token even for fresh configuration. Shipping the adapter does not enable its 13 tools. | Cover independently approved fresh provisioning and denial of unapproved migration grants. Verify capabilities with the synthetic alias socket. |
| Upgrade and role separation | The installer refuses an existing native installation and writes worker configuration once. Legacy preflight checked owner membership in the client group. | Exercise upgrade and rollback while preserving device and scope data. Refuse legacy migration with the owner in the bot group. Verify separate approvals for new senders and filter access, including rollback on a failed probe (`7d0174a`). |

## More historical regressions to port

| Reference | Scenario to reproduce offline |
| --- | --- |
| `tests/test_authenticated_outgoing.py` | Change Reply-To after a scheduled preview and verify no draft. Check immediate reply-all with no schedule grant, exclusion of self and Bcc, Cc and ParentID. Refuse implicit plaintext downgrade and inspect the encrypted forwarded EML. |
| `tests/test_authenticated_filters.py` | Reject provider check issues, stale rules and duplicate reorder IDs. Verify the entire order, pause, resume, replace and delete through the owner socket. |
| `tests/test_authenticated_mail.py`, `tests/test_native_arrival.py`, `tests/test_protonlite.py` | Exercise empty poll, batch continuation, changed source folder, per-message failure, redacted verification result and a draft forward. |
| `tests/test_dav.py::test_rate_limit_and_late_commit_on_resume` (`ea7c99f`) | Simulate an interrupted 2,941-contact import. Of 100 writes, 96 commit immediately and one later. Reconcile UIDs before retrying only the remaining three. Refuse collisions. |
| `tests/test_backup.py` (`b103229`) | Restore only missing contacts and events from encrypted backup. Reject remapped calendars and reconcile ambiguous writes. Contact merge undo and Drive versions do not cover this workflow. |

Run these cases with generated identities, private temporary directories
and the mock-linked owner. Keep production credentials, live delivery and
device configuration outside automated tests.
