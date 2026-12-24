# Migrate a standalone connector under tini

Use this procedure on an existing Linux x86-64 or ARM64 Python installation
without systemd. It maintains separate native binaries, credentials and worker
identity. The installer saves the original relay and leaves the old services
in place until the administrator schedules the switch. A new installation,
a systemd migration and a native upgrade use different procedures.

## Optional offline verification

After verifying the archive digest, a regular user with jq can run
`./offline.sh` from the extracted package. This checks the manifest,
launches only the packaged worker with a synthetic policy and redirects
both adapters to absent sockets in a private temporary directory. It
checks initialization, 94 tool schemas, 23 grants and unavailable service
reporting. This cannot validate the installed relay or real account.

## Before installation

The administrator needs a persistent, trusted filesystem, a private root shell,
a current glibc distribution with /proc, GnuPG, CA certificates, tzdata,
GNU coreutils, getent and useradd. The kernel must permit Unix sockets,
memfd sealing, close_range, privilege dropping and seccomp filters.
Use an init such as tini to reap orphan processes. Provide a way to run
three foreground processes under the correct accounts after every restart.
Tini alone does not restart a failed service.

Check the existing system before making changes.

- Confirm the administrator can restart the old listener with
  `/usr/local/bin/vultimail-ctl start` and the owner can resume the original
  adapters with `vultimail-setup --start`. Record startup settings, confirm
  backups and keep the original owner, installation, configuration, Python
  dependencies and encrypted state intact.
- Require the original root-owned 0755 shell relay, root-only 0700
  `/etc/vultimail` and 0600 `config.json`, plus existing owner-controlled
  0711 adapter directories under `/var/lib`. The installer checks the known
  relay digest. Stop if the identity, listener or existing policy differs.
- Use the existing distinct bot and login owner. Only the bot should be in
  `vultimail-clients`. Compare `id -nG "$BOT"` with `id -nG` in the actual
  bot session. Refresh that login if its active groups are stale. Never
  grant wider socket access.
- Keep private commands and files away from agents. Never share secrets,
  private profiles, raw capability output or login prompts. Review any
  existing managed DAV deployment separately. This cutover does not transfer
  device credentials, DAV writes or pairing state.

## 1. Prepare alongside Python

The administrator verifies the architecture-specific archive against a
trusted digest before extraction into a private root-controlled directory.
From the extracted `vultimail-native` directory set BOT and OWNER to the two
verified account names, then run the following in Bash. Stop at any error.

```bash
set -euo pipefail
: "${BOT:?set existing bot}" "${OWNER:?set existing login owner}"
sha256sum -c SHA256SUMS
umask 022
./install "$BOT" --owner "$OWNER" --migrate-container
admin=/opt/vultimail-native/install
bin=/opt/vultimail-native/libexec
id -u vultimail-native-worker
umask 077
work=$(mktemp -d /root/vultimail-migration.XXXXXXXX)
"$admin" --export-policy >"$work/worker-export.json"
```

Keep the work directory path privately. A failed install may leave files or a
service account. Inspect partial changes before retrying. Do not run the
systemd upgrade commands. The new dedicated worker is separate from any
existing Python worker.

Deliver the redacted export privately to the login owner in a 0600 file.
It contains sender addresses and policy but no usable token or SimpleLogin key.
The administrator keeps an independent copy for review.

## 2. Private owner preparation

Follow [owner migration](../proton/ENROLLMENT.md#migrate-a-protonlite-account)
using the printed UID of `vultimail-native-worker`, the original sign-in
identity and the same existing service restrictions. Use a new private owner
directory. The worker UID is distinct from the login owner's UID. Do not
copy a legacy session. Import the approved folders and senders by omitting
those two fields. Explicitly list authorized cleanup grants if they were
previously active. The following mapping describes how to select existing
permissions in the profile. Omit anything missing from the approved scope.

| Export | Owner profile |
| --- | --- |
| Mail | `mail` true and `grants` containing only the original mail grant names |
| Contacts | `contacts` and `worker_contacts` true, `contact_grants` with the original contact and group grants |
| Calendar | Same `calendar_id` and any extra pins, `worker_calendar` true, original `worker_rsvp`, `worker_event_create`, `worker_event_edit`, `worker_calendar_admin` and `worker_event_delete` flags |
| Drive | Same `drive_root` and `drive_grants`. Retain only previously approved destinations when sharing is authorized |

Keep the exact default `calendar_id` and the existing `calendars` map.
For example, a primary and a shared secondary can use
`"calendars":{"calendar-2":"REPLACE_WITH_EXISTING_SHARED_ID"}`.
Preserve alias numbers and any `calendar_high_water`. Omit excluded
calendars. A worker export cannot reconstruct this private selection.
Verify blocked senders and every private service pin independently. Stop
if a restriction cannot be represented. Run `--migrate`, then `--login`
in the owner's private terminal and `--check-access` with the new service
stopped. Leave credentials, GPG and authentication challenges to the owner.
Hand off only the protected new `worker.json` to the administrator.

On headless hosts the owner still needs a private controlling terminal.
Use a working GPG agent and terminal pinentry for that login. Set
`export GPG_TTY="$(tty)"` in the private interactive shell when needed.
The native service uses batch GPG. Check that the key works without an
interactive service prompt. Never pass a passphrase to a launcher or
enable unattended credential capture. Enter a requested TOTP only in the
private login prompt. For CAPTCHA, follow the [private owner
instructions](../proton/ENROLLMENT.md#sign-in-privately) in that same
terminal. Stop on failure, a hardware-key challenge or an unavailable
private terminal. Keep Python serving.

MCP invitation actions derive from the send permission, approved senders
and permitted calendar operations. The native worker does not import
`dav-invitations.json`. Keep any existing DAV invitation policy with its
gateway. Matching MCP actions alone does not validate DAV invitations.

For an existing SimpleLogin attachment, prepare a separate owner-only
`~/.config/vultimail-aliases/simplelogin.json` in a 0700 directory with
file mode 0600. Use the same approved account, a fresh independent random
64-character lowercase hex IPC token, the private API key in `key` and the
original boolean `write`, `forwarding` and `delete` flags. See
[alias permissions](../proton/aliases/README.md). Provide a separate
protected `alias-worker.json` containing only `token` and the three flags.
Never give the administrator the API key. Do not change the Python file.

## 3. Match the worker policy

As administrator, place only the two handoffs in the private work directory
as root-owned 0600 files. For a deployment with SimpleLogin run

```bash
"$admin" --configure <"$work/worker.json"
"$admin" --attach-simplelogin <"$work/alias-worker.json"
"$admin" --check-container
"$admin" --commit-access
"$admin" --check-container
```

Without an existing attachment omit the attach and commit commands.
Configuration is create-only. Check the reported counts. The gate compares
actual sets of effective grants, services, folders and senders, the owner
UID, event deletion and SimpleLogin flags. Different order is allowed.
A failed pending alias attachment can be reversed with `--rollback-access`.
Leave Python serving on any mismatch. The relay remains unchanged.

## 4. Switch during maintenance

1. Disconnect the MCP client and pause automatic restarts and DAV traffic.
   The existing managed DAV bridge also uses the MCP relay. Schedule
   downtime and pause its process through its existing process manager.
   **Do not run `vultimail-dav --stop`** because it removes the managed
   configuration. Keep the route, devices, profiles and state unchanged.
   If you cannot pause and restore it safely, defer the switch.
   Drain requests. As administrator run `/usr/local/bin/vultimail-ctl stop`.
   The owner stops only the original ProtonLite and SimpleLogin processes
   using their existing process manager. On the legacy tmux deployment
   verify the exact sessions on the vultimail server first. Do not reset
   enrollment or remove managed DAV configuration.
2. Confirm the three socket paths are free. Never remove a live socket or
   an unknown file. If a stale adapter socket remains, have the owner
   verify its identity and that no process owns it before moving it aside.
3. Administrator runs `"$admin" --switch-container` from the trusted root
   session. This checks the policy again and atomically replaces only
   `/usr/local/bin/vultimail-mcp`. Compare it to the verified archive with
   `cmp ./vultimail-mcp /usr/local/bin/vultimail-mcp`. Also compare
   `libexec/vultimail-blood` and `libexec/vultimail-container` against their
   installed copies.
4. Start each command below as a **separate foreground job** under the
   container's process manager, with standard file descriptors open, a
   trusted environment and core dumps disabled. Set HOME correctly for
   the existing owner. Use the actual private directory from step 2.
   Keep the password, login codes and API key out of arguments and the
   environment. Wait for each expected socket before starting the next job.

| Identity | Command | Socket |
| --- | --- | --- |
| Login owner | `VULTIMAIL_AUTH_DIR="$HOME/.local/share/vultimail-auth" /opt/vultimail-native/libexec/vultimail-auth` | `/var/lib/vultimail-protonlite/adapter.sock` |
| Login owner, if attached | `/opt/vultimail-native/libexec/vultimail-container --aliases` | `/var/lib/vultimail-simplelogin/adapter.sock` |
| Administrator | `/opt/vultimail-native/libexec/vultimail-container --worker` | `/run/vultimail.sock` |

The worker listener binds as root. Each accepted session runs under
`vultimail-native-worker` with supplementary groups cleared and a sealed
policy descriptor. The alias listener accepts the owner and dedicated
worker. Both supervisors refuse existing sockets. Drain clients before
SIGTERM. Restart the worker listener after approved policy changes.

### Standalone tmux example

For a supervised maintenance trial, use a separate tmux server name.
Start with no existing sessions under this name. Run the following from
the login owner's shell after private enrollment and the relay switch.
Verify the first socket before launching the second job.

```bash
umask 077
ulimit -c 0
tmux -L vultimail-native new-session -d -s auth \
  'exec env VULTIMAIL_AUTH_DIR="$HOME/.local/share/vultimail-auth" /opt/vultimail-native/libexec/vultimail-auth'
tmux -L vultimail-native has-session -t =auth
test -S /var/lib/vultimail-protonlite/adapter.sock
# Only with a SimpleLogin attachment
tmux -L vultimail-native new-session -d -s aliases \
  'exec /opt/vultimail-native/libexec/vultimail-container --aliases'
tmux -L vultimail-native has-session -t =aliases
test -S /var/lib/vultimail-simplelogin/adapter.sock
```

In a separate trusted root shell run

```bash
umask 077
ulimit -c 0
tmux -L vultimail-native new-session -d -s worker \
  'exec /opt/vultimail-native/libexec/vultimail-container --worker'
tmux -L vultimail-native has-session -t =worker
stat -c '%U:%G %a' /run/vultimail.sock
```

Allow each listener to initialize. Recheck both the session and listener
before continuing. To stop a job after draining, identify the exact pane
with `tmux -L vultimail-native display-message -p -t =worker '#{pane_pid}'`,
verify the executable and account and send SIGTERM to that PID. Use the
owner's server for `=aliases` and `=auth`. Do not kill unrelated sessions.
Tmux survives logout only. Before production, register the three foreground
commands in the host startup mechanism with their separate identities,
bounded restarts and readiness checks. Use one launcher per job. Disable
the old startup hooks during the switch. If the container is ephemeral
and cannot persist these jobs and their private state, keep the old setup.

## 5. Phase 1 and rollback

Verify the listener is root:vultimail-clients 0660 and the expected
foreground jobs are healthy. Relaunch the MCP client in a fresh authorized
bot session so it drops the old socat process. Check active groups in the
new session and confirm the executable path against the release. Follow
[the connector check](../CONNECTOR.md#check-and-connect-the-bot).
Require successful initialization, every tools/list page, unique names,
object schemas and `capabilities` with `{"check_services":true}`.
Compare all original grants, senders, folders, service status and flags,
including invitation actions and SimpleLogin. Stop on errors or unknown
availability. No mailbox contents or writes are needed. Confirm persistence
and restart behavior before retiring the old startup path.

To revert, pause clients and stop native restarts. Drain traffic. Stop the
new worker listener first, then the alias listener and native owner.
Confirm the shared paths are free. If the relay was switched, the
administrator runs `/opt/vultimail-native/install --restore-container`.
This restores the saved Python relay even if the new policy is unusable.
Compare the restored relay to the saved original under
`/opt/vultimail-native/relays/legacy`. The owner resumes the original
adapters and the administrator runs `/usr/local/bin/vultimail-ctl start`.
Restore original startup settings and reconnect the MCP client to drop
any old native session. On either successful cutover or rollback, verify
the connector first, then resume and check the previously active managed
DAV gateway and its existing collections before resuming device traffic.
Do not start a second gateway on the same endpoint. After rollback leave
native state inactive and protected. This process
does not undo remote account changes.
