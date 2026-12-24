# Workflow regression audit

The reference is [1952659](https://github.com/jpthor/vultimail/tree/1952659).
The [coverage matrix](COVERAGE.md) covers discovery and dispatch. These
additional tests exercise historical workflows and failure cases with
synthetic identities. They do not measure frequency of use or certify
live interoperability.

## Setup, upgrades and DAV

| Historical risk | Current check |
| --- | --- |
| Incomplete archive | `native/check-package.sh` compares all shipped files with the manifest and checks executables, templates and local guide links before and after archiving. |
| Owner mismatch or overexposed policy | `TestOwnerBoundary` requires silent refusal before listening. It verifies token rotation, blocked domains and owner denial through MCP. |
| No pinned DAV candidate or isolated family accounts | `tests/check_enrollment.sh` and `TestDAVBootstrap` cover owner export, two DAV-only accounts, separate sockets, restart and discovery. `TestOwnerSharedRestart` covers stale socket recovery and protecting a live listener. See [private enrollment](../proton/ENROLLMENT.md). |
| Cold Android sync, fixes `ca64888` and `4fa3d9c` | `dav-blood/gateway_test.go` checks discovery during a stalled 2,969-card inventory, missing sync tokens, a 50-card multiget and delayed calendar scans. Collection OPTIONS can bypass inventory. Same-collection work remains serialized. |
| Alias setup and sender refresh, fix `7d0174a` | `tests/native_access_linux.sh` exercises a fresh alias policy, owner-UID stats socket, credential separation, stale worker refusal and rollback. Owner tests cover interrupted changes and active sender inventory. |
| Replacing an existing installation | `tests/native_upgrade_linux.sh` exercises the [upgrade procedure](UPGRADE.md), including a missing old template or utility, refusal of a substituted path, preservation of configuration and rollback before commit. |

## Mail, import and recovery

| Historical workflow | Current check |
| --- | --- |
| Reviewed reply-all and encrypted forwarding | `proton/crypto/mail_delivery_test.go` and related fixtures check stale recipients, immediate and scheduled replies, Bcc and self exclusion, recipient classification and signed encrypted EML round trips. |
| Filters and arrivals | `proton/crypto/mail_regression_test.go` and the worker fixtures exercise provider check failures, order changes, rule lifecycle, stale folder membership, per-message failures, cursors and polling through draft creation. |
| Interrupted 2,941-contact import, fix `ea7c99f` | `native/tools/import_test.go` exercises throttling, a partially acknowledged batch and a late commit. The [importer](IMPORT.md) reconciles UIDs before another write. |
| Encrypted backup and recovery, fix `b103229` | `native/tools/backup_test.go` independently opens a v1 archive, writes a compatible fixture, checks tampering, extracts exact records, selects a missing UID, rejects changed inventory and calendar pins, and simulates a lost response. Blood tests cover detached records across windows and exclusions from [automatic restore](RECOVERY.md). |

## Boundaries

The Linux release build uses mock-linked programs with temporary state.
Run privileged installation checks only in a disposable systemd guest.
The tests do not activate production units or exercise a real GPG key,
provider account, external alias service, TLS route or physical phone.
Synthetic device grants exercise discovery without disclosing a password.
Phone pairing and live sender confirmation still require the owner.
A provider can change records between reconciliation and submission. Stop
after an uncertain write and inspect the current state before proceeding.
