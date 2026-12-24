# Upgrade an existing native installation

This procedure applies to an existing `/opt/vultimail-native` deployed by
the Blood installer, including one staged alongside a legacy connector.
For a first installation or an existing Python-only deployment follow
[installation and migration](README.md).

An upgrade replaces the native executables, licenses and service templates.
It preserves the installation marker, owner and worker UIDs, policy files,
sessions, device credentials, calendars and sync ledgers. It leaves the
legacy relay and system units intact on migrated systems. Existing
customizations to managed unit files are replaced. Keep site-specific
settings in systemd drop-ins and review their compatibility first.

## Maintenance window

1. Use a trusted package for the host architecture. Verify its digest
   independently before extraction, then extract into a root-controlled
   private directory. Change into the extracted `vultimail-native` directory
   and run `sha256sum -c SHA256SUMS`. Confirm all [host prerequisites](README.md)
   and install procps for the executable path check. Keep the extracted
   package and the previous trusted installer until validation is complete.
2. Complete or roll back any pending access changes. Back up private state
   independently. Release rollback restores executable and unit files,
   leaving application data and remote changes untouched.
3. Stop clients, socket activation and all native processes. The administrator
   stops `vultimail.socket` or, on a migrated system,
   `vultimail-native.socket`. The owner stops DAV, per-label owners, alias
   socket and owner service through their user manager. Drain worker and
   alias requests. Ensure the legacy socket remains stopped during cutover.
4. From the extracted package, as root run `./install --upgrade`. The installer
   checks the package manifest, installed file ownership and unit restrictions.
   It snapshots managed files privately and records a pending release before
   changing them. Each replacement uses a same-directory rename. The entire
   operation spans multiple files. Keep services stopped throughout the change.
5. On success the owner runs `systemctl --user daemon-reload`. Start only
   the previously approved units in their normal order. Verify the owner,
   then the authorized socket, [connector](../CONNECTOR.md), and
   [DAV health](../dav-blood/README.md). Check permissions before writes.

## Commit or roll back

After successful checks the administrator runs
`/opt/vultimail-native/install --commit-upgrade`. This closes the rollback
window. No services are enabled by the installer.

If validation fails, stop the same processes and sockets again and run
`/opt/vultimail-native/install --rollback-upgrade` as root. For an interrupted
upgrade where the installed installer may still be the old version, use
`./install --rollback-upgrade` from the exact trusted package used to upgrade.
The owner reloads their user manager before resuming the old services.

If a replacement fails, the installer tries to restore the prior release.
A remaining `/opt/vultimail-native/pending-release` blocks a second upgrade.
Rollback refuses changed snapshots and unexpected edits to managed files.
Keep services stopped while investigating a failure. Do not delete a
pending marker to bypass the checks.

The installer retains root-only `.release-*` directories under
`/opt/vultimail-native` for inspection. Each contains copies of the managed
files from both releases. Allow disk space for both sets. Keep the snapshot
until the transaction is closed and rollback is no longer needed.
