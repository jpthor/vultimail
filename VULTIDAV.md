# VultiDAV on a small VPS

The agent keeps running VultiMail through `/usr/local/bin/vultimail-mcp`. Phones sync over HTTPS with a separate Linux x86-64 executable, `vultidav`. It includes Python, the pinned ProtonLite fork and the DAV stack. The VPS can serve multiple accounts while the agent machine is off. Each user authorizes a new Proton session on the VPS. Existing VultiMail enrollments and phone pairings stay on the old host.

This is an experimental deployment for people who trust the **same VPS administrator**. Each account has its own session, device credentials, calendar bindings, SQLite resource names and in-memory collections. All accounts share one process and Unix user. A privileged administrator or compromised service can access all accounts. Proton sessions contain sensitive reusable credentials and key material, have broader authority than DAV, and are stored unencrypted in owner-only files under `/var/lib/vultidav`. Protect storage and backups with encryption. Keep that directory, enrollment terminals, QR codes and device passwords away from agents. Use separate VPSs for mutually untrusted tenants.

## Username

Use **`vultimail`** on every iPhone and Pixel. DAVx⁵ receives it automatically in the QR profile. Each device password includes its account label and a random secret. Use the entire password, including the label and dot. Each `address` in the config identifies the Proton account for enrollment. The Linux service user and group are also `vultimail`. The executable and systemd unit remain `vultidav`.

## Pinned Linux release

Download the [VultiDAV 0.1.1 release](https://github.com/jpthor/vultimail/releases/tag/vultidav-v0.1.1) into an empty staging directory. The small deployment archive contains only the installer, service unit, example config, Caddy example and notices. Verify both files before extraction.

```sh
set -eu
base=https://github.com/jpthor/vultimail/releases/download/vultidav-v0.1.1
curl -fsSLO "$base/vultidav-linux-x86_64"
curl -fsSLO "$base/vultidav-deploy.tar.gz"
PIN=c466555830de6d4bcf4995556ff090ab1f8323286fa4200fa26148e26907c795
printf '%s  %s\n' "$PIN" vultidav-linux-x86_64 | sha256sum -c -
echo '033dbe808cafc6182aa1d58346f792cab459ecda539101c44d8534583bc43e8f  vultidav-deploy.tar.gz' | sha256sum -c -
tar xzf vultidav-deploy.tar.gz
cp example.toml config.toml
```

## Agent deployment

1. Use a separate Debian 13 or Ubuntu 24.04 x86-64 VPS with systemd. Keep the existing VultiMail worker on its agent host. The installer refuses to reuse an unrelated `vultimail` account. Choose a dedicated HTTPS hostname. Keep TCP 5232 on loopback. Keep access logs, request tracing, caching and URL analytics off for DAV, including the one-use QR path. Terminate TLS at a trusted reverse proxy. The [Caddy site](deploy/vultidav/Caddyfile) is an example. Replace its hostname, merge it into the existing proxy config and validate the proxy before reload. Preserve Authorization, DAV methods, request paths and response headers.
2. Follow the pinned download steps above in a private directory. Verify both digests before running the [installer](deploy/vultidav/install.sh). Keep the [unit](deploy/vultidav/vultidav.service) beside it.
3. Edit `config.toml` using the [example](deploy/vultidav/example.toml). Replace the origin and both example addresses. Each account needs a unique short identifier, an active full Proton address and the exact names of calendars already visible on that account. Accept shared calendars privately in Proton first. The first calendar becomes the DAV default path. Keep that order stable. Omit calendars for contacts alone. The colors affect DAV clients that honor calendar colors. The server never creates shares or changes Proton permissions.
4. From the staging directory, deploy with the following commands. Use the pin from the download step and replace the domain. The command validates the staged binary and config before installing them, then enables and restarts the service.

```sh
sudo ./install.sh ./vultidav-linux-x86_64 ./config.toml "$PIN"
sudo systemctl is-active vultidav
for kind in carddav caldav; do
  curl --silent --show-error --output /dev/null --write-out '%{http_code}\n' \
    "https://dav.example.org/.well-known/$kind"
done
```

Both requests should return **401** after startup. This checks HTTPS and the authentication challenge. Verify sync separately after enrollment. The initial launch unpacks the bundled runtime into the service user's private cache. There is no runtime download. Unenrolled accounts are skipped. Keep the prior binary, digest and TOML to roll back with the same installer. Never copy sessions from VultiMail or run two servers on the same state.

## Private owner setup

Use a private administrator-controlled terminal for each account. Do not grant a user shell access as the shared service account. Stop the service during enrollment. The sign-in and any verification stay with the relevant owner. Each login must match the configured address and resolve every listed calendar unambiguously.

```sh
sudo systemctl stop vultidav
sudo -Hu vultimail /usr/local/bin/vultidav enroll alex
sudo -Hu vultimail /usr/local/bin/vultidav enroll sam
sudo systemctl start vultidav
```

On error start the service again for the other users. Correct the failed account privately. Re-enrollment checks the original Proton user and existing calendar IDs. Append new calendars and re-enroll to bind them. Existing devices keep their original grants. A different account or replaced calendar requires a new configuration key and new pairings. Revoke retired sessions privately in Proton.

Pair devices separately under each user. The following examples are for Alex. Substitute `sam` for Sam's devices. Use `--contacts-only` for a limited grant.

```sh
sudo -Hu vultimail /usr/local/bin/vultidav pair alex pixel --qr
sudo -Hu vultimail /usr/local/bin/vultidav pair alex iphone
```

* Scan the private QR in DAVx⁵ within five minutes and authenticate promptly. Select Proton Contacts once and the calendars you want.
* On iPhone add CardDAV under Contacts accounts and CalDAV under Calendar accounts. Use the same HTTPS host, username `vultimail` and complete generated iPhone password for both.
* To revoke a device or replace an expired ticket, run `sudo -Hu vultimail /usr/local/bin/vultidav revoke alex pixel` privately. Revocation takes effect on the next request. Pair again for a new secret.
* Pause the old phone sync account before enabling the new one to avoid duplicates. Verify a disposable contact and a simple event both ways with each account before changing phone defaults. Keep backups. Server-side deletion via DAV is disabled. Numbers are preserved as entered. See [record and calendar limitations](DAV.md#what-syncs).

## Capacity and monitoring

Start with `max_parallel = 1` for a small VPS. Accounts queue in arrival order, with at most one pending or running provider call per user. Each page or record releases its slot. Backoff happens outside the queue. One slow operation can delay the next turn. Two HTTP requests per user can run at once. Excess requests receive 503 with a retry delay. Each collection loads on authenticated demand. Cold sync can return 503 for several minutes. After ten minutes the next sync starts a refresh.

The config supports 1–16 users, up to eight calendars each and 1–8 simultaneous provider calls. These are input limits, not sizing guarantees. Loaded collections stay in RAM. The systemd unit applies memory pressure at 384 MiB and a hard ceiling at 512 MiB. Check `systemctl show vultidav -p MemoryCurrent -p MemoryPeak -p NRestarts` after real address books have loaded. Leave room for the OS and proxy. Increase memory or split users across hosts before increasing parallelism. An out-of-memory restart affects everyone. Check `journalctl -u vultidav` for skipped account labels or retry categories. Never send raw logs or private state to a third party.

## Build and verify

From a trusted checkout with Python 3.12 and Bash run `deploy/vultidav/build.sh`. The build uses hash-checked dependency locks, PEX 2.109.5 and embedded CPython 3.12.16 from the 20261215 standalone build. It writes `dist/vultidav-linux-x86_64` and its checksum. Each new artifact gets its own deployment pin. Run `deploy/vultidav/smoke.sh` as a non-root user on Linux with port 5232 free. CI runs the multi-account tests and packages the binary and checksum as an artifact.
