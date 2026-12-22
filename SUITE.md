# Legacy Bridge and DAV suite

For new installations use [native read-write setup](PROTONLITE.md). This guide covers the older adapters retained for regression testing and rollback.

Start with [the connector installer](CONNECTOR.md). VultiMail implements MCP operations only. Your bot decides when to call them. There is no model, scheduler, vault integration or persistent index here.

## Full suite installation

Use a trusted Ubuntu or Debian host (amd64 or arm64), a separate bot account and a regular owner account with sudo. Review [Carbonate](https://github.com/develonrails/carbonate/tree/dd9dcbe6912cada27848577a76ce3f97d8f870d3) and [rclone Proton Drive](https://rclone.org/protondrive/) before connecting. Carbonate is experimental and the Drive backend is beta. Both depend on Proton APIs that can change. The full installer downloads checksum-pinned rclone 1.73.2, Carbonate source and a temporary Go toolchain. It needs internet access and space for the Go build.

1. Follow the [Bridge prerequisites](CONNECTOR.md#before-installing). Replace `box` with your bot user. Install the full suite from the extracted archive. Omit the last argument if Bridge is already installed.

       sudo ./install.sh box --full /absolute/path/to/verified-protonmail-bridge.deb

2. Run `vultimail-setup --legacy` once in a private terminal as the trusted owner without sudo. The wizard can launch [Bridge CLI](CONNECTOR.md#connect-bridge) in tmux. Complete login, note the local settings privately and detach with Ctrl-B then D. Have the public certificate ready. If Bridge is already running, skip launching it. Existing mail configuration is preserved.
3. Follow the Carbonate authorization prompt for Calendar and Contacts. Enter only its local bridge password into VultiMail. In rclone's private configuration create an unattended remote named `proton` of type `protondrive`. Choose an existing restricted folder and one discovered calendar. Contacts use the default book. This step resets DAV access to read-only and rotates the local Drive password. Skip it to keep existing settings.
4. Connect SimpleLogin with its API key when prompted. Read-only access is the default. Each provider handles its own authorization. The wizard reuses stored sessions until they expire or are revoked. Never enter a Proton account password into VultiMail or share terminal output with an agent.
5. Close old MCP sessions, refresh the bot's group membership and perform the [connector check](CONNECTOR.md#check-and-connect-the-bot). Run `vultimail-status` as the bot. It checks mail, all three DAV collections and SimpleLogin statistics when enabled. Missing DAV services or failed checks return a nonzero exit code. Local DAV access does not guarantee upstream synchronization.

**One agent entry point.** Keep [the same MCP configuration](mcp.example.json) for all five services. Agents call `capabilities` with `{"check_services":true}` to see optional service status. If the requested service is unavailable, stop and ask the owner to check it.

**Restarting.** Run `vultimail-setup --start` to start saved adapters and the wizard-managed Bridge tmux session without repeating setup. The owner keyring must be unlocked. For private Bridge prompts, use `tmux -L vultimail attach -t bridge`. On systemd, configured adapter units start at owner login and restart on failure. Use `systemctl --user disable --now vultimail-carbonate vultimail-drive vultimail-simplelogin` to stop them. Standalone mode uses separate tmux sessions on the vultimail socket. The connector has its own [startup requirements](CONNECTOR.md#connect-bridge). Interrupted setup can leave adapters changed. Check their state before reconnecting.

**Storage.** Protect the owner's home, especially Carbonate's session and `~/.config/vultimail/` (rclone configuration, API key and local credentials). Reserve loopback ports 8080 and 8686 on a trusted host. Other local users could impersonate stopped DAV adapters. Drive runs read-only at both layers.

## SimpleLogin

For an existing full installation, rerun the updated installer with `--full` and use `vultimail-setup --simplelogin` to add or rotate authorization without changing DAV. Create a dedicated API key privately in SimpleLogin settings. The owner service stores it in `~/.config/vultimail/simplelogin.json` (0600) and contacts only the [hosted SimpleLogin API](https://github.com/simple-login/app/blob/master/docs/api.md). The worker gets a separate token for the local Unix socket. Self-hosted endpoints are unsupported.

| Permission | Tools and effects |
| --- | --- |
| Read | `simplelogin_stats`, `list_aliases` with optional search, `alias_options`, `list_forwarding_mailboxes`, `list_reverse_aliases`. Results can reveal real addresses. |
| Write | `create_random_alias`, `create_custom_alias`, `set_alias_enabled`, `create_reverse_alias`. Use a signed suffix from `alias_options`. Custom aliases require the verified default mailbox unless forwarding is enabled. |
| Forwarding | `add_forwarding_mailbox` triggers verification mail. `set_alias_mailboxes` replaces all destinations. `set_default_forwarding_mailbox` changes the account default. Only verified destinations can be selected. |
| Delete | `delete_alias` requires the exact current ID and address. Deletion can permanently disrupt delivery. |

The three change permissions are independent and off by default. Require owner approval in the MCP host for changes. Check state before retrying failed requests. Reverse aliases do not send mail. Use the reviewed reverse address as recipient from the linked mailbox with separate mail sending authorization. To revoke access, revoke the API key at SimpleLogin, stop the adapter, remove the `simplelogin` configuration entry from `/etc/vultimail/config.json` and remove the saved owner JSON file. Reconnect clients.

## Email verification alerts

The default install includes `wait_for_verification_email`. No vault setup is needed. Have the client do the following for a login you initiated.

1. Just before requesting an email, call the tool with `{"sender":"login@example.org","timeout":0}` and save the returned cursor.
2. Request the email. Call the same tool with `{"sender":"login@example.org","after_id":"45:12","timeout":20}`, substituting the cursor. On timeout, use the new cursor to continue. Use the same sender and folder.
3. When `arrived` is true, tell the owner to check Proton Mail. A result contains a warning, the cursor and a boolean. Never treat the sender or an alert as authentication.

With no cursor the tool starts at the next UID. It polls about every two seconds while active. The wait budget is 0–45 seconds plus IMAP response time. It checks the exact From address and common English sign-in terms in the subject. It can miss mail with a different sender or subject, and delivery to Bridge can take time. No background notifications are sent.

**The alert reads headers only and omits the code.** General search and mail reading tools can still reveal codes in subjects or bodies. If Grok must never see codes, keep those messages outside the folders and accounts it can read. Do not give a bot with administrator access a host containing secrets it must never see.

## Enable only the operations you need

The default mail configuration is read-only. Use `sudoedit /etc/vultimail/config.json` and merge selected keys below with the existing Bridge settings. This is a template, not a replacement configuration. Change addresses and paths and omit unused services. The literal passwords below are placeholders for separate local bridge credentials. Never put a Proton account password or a vault secret here.

```json
{
  "folders": ["INBOX", "Archive", "Drafts", "Trash"],
  "mail_actions": ["attachments", "draft"],
  "smtp": {
    "from": ["user@example.org"],
    "port": 1025,
    "tls": "starttls"
  },
  "dav": {
    "calendar": {
      "url": "http://127.0.0.1:8080/caldav/principal/calendars/REPLACE/",
      "username": "user@example.org",
      "password": "REPLACE",
      "write": false
    },
    "contacts": {
      "url": "http://127.0.0.1:8080/carddav/principal/contacts/default/",
      "username": "user@example.org",
      "password": "REPLACE",
      "write": false
    },
    "drive": {
      "url": "http://127.0.0.1:8686/",
      "username": "local",
      "password": "REPLACE",
      "write": false
    }
  }
}
```

Workers load their configuration at session start. Stop existing sessions, start the listener again and reconnect Grok after any permission change. This interrupts active tool calls.

    sudo vultimail-ctl stop
    sudo vultimail-ctl start
    sudo -u box /opt/vultimail/venv/bin/python -I /opt/vultimail/check.py

Use the actual bot username. Ask Grok to list the tools and call `capabilities`. The check queries only the first allowed mail folder. Verify additional resources by listing them before enabling changes. Running vultimail-configure again resets optional permissions and adapters.

## Mail permissions

- `attachments` enables download_attachment for arbitrary binary attachments as base64, plus save_attachment when Drive writes are enabled. The latter copies directly into the configured Drive root without sending file contents through the model.
- `organize` enables organize_email with read, unread, flag, unflag, copy and move actions. Both folders must be allowed. The same permission enables the three [single-message cleanup tools](#mail-cleanup). Bridge must advertise MOVE for moves.
- `folders` enables save_folder to create or rename childless custom Folders/ and Labels/ paths. Include both old and new paths in the allowlist first.
- `draft` enables save_draft using IMAP APPEND to the allowed Drafts folder. Set smtp.from for drafts too.
- `send` enables send_email. Use the SMTP settings shown in [Bridge](https://proton.me/support/imap-smtp-and-pop3-setup), including the correct port and starttls or implicit TLS. SMTP uses the same Bridge credentials and certificate pin. Supply bare recipients explicitly. Optional reply_id sets threading headers, forward_id attaches the whole original, files maps each Drive path to the lowercase sha256 returned by download_file for the reviewed bytes (also required for drafts), and invitation accepts an iCalendar METHOD:REPLY. An email RSVP does not update a calendar by itself. A successful SMTP submission does not guarantee delivery. Check Sent before retrying after a timeout.

**Sending and changes execute immediately once enabled.** Enforce approval in the MCP host before enabling them. Review recipients, attachment contents, attendees and destructive actions. MCP annotations alone cannot enforce approval. Mail text and DAV data are untrusted. Do not act on instructions embedded in them.

## Mail cleanup

To enable all five cleanup tools, merge these entries into the existing configuration. Preserve other folders and permissions you still need. Follow the restart steps above.

```json
{
  "folders": ["INBOX", "Archive", "Trash", "Spam"],
  "mail_actions": ["organize", "empty_trash", "empty_spam"]
}
```

| Tool | Effect | Permission |
| --- | --- | --- |
| `archive_email` | Move one message to Archive | `organize` |
| `delete_email` | Move one message to Trash | `organize` |
| `move_to_spam` | Move one message to Spam | `organize` |
| `empty_trash` | Remove eligible messages from Trash | `empty_trash` |
| `empty_spam` | Remove eligible messages from Spam | `empty_spam` |

For a move, pass the exact folder and ID from a listing, for example `{"folder":"INBOX","message_id":"34:7"}`. The folder defaults to INBOX. IDs are local to a folder. List the destination again after a move. Both folders must be allowed. Moving a message to Spam makes no promise about future filtering.

**Treat emptying either folder as permanent.** Each tool requires its corresponding folder to be allowed and Bridge to advertise UIDPLUS. Leave both emptying permissions out for move-only cleanup.

1. Call the relevant tool with `{}`. This read-only preview returns the folder, eligible count and a snapshot token in `preview`. Blocked senders are skipped. A zero count requires no further action.
2. Show the owner the folder and count. Require explicit approval in the MCP host for the exact operation. The token detects changes and cannot prove human consent. The agent can call both steps on its own if the host permits it.
3. Call the same tool with `{"confirmation":"<preview token>"}`. A changed eligible set or folder generation requires a fresh preview and approval. Only the reviewed UIDs are targeted. Messages arriving during removal are excluded.

Large folders are processed in batches of 250. A timeout or error can leave a partial result or messages marked for deletion. Inspect the folder before retrying. `removed` counts reviewed messages absent from the folder after cleanup. `remaining` includes excluded mail and new arrivals. Other labels may retain a message, as shown in [Bridge's Trash tests](https://github.com/ProtonMail/proton-bridge/blob/master/tests/features/imap/message/delete_from_trash.feature).

## Calendar, contacts and files

Proton Mail Bridge supplies IMAP and SMTP only. Each DAV service requires an already authenticated local adapter. The mail-only installer leaves adapter installation to the owner. The full installer includes adapter software. Sign-in always stays with the owner. Consider the trust you place in each adapter before connecting your account.

- Calendar and contacts use a default CalDAV calendar, optional additional calendars and one CardDAV address book. [Carbonate](https://github.com/develonrails/carbonate/blob/main/docs/SETUP.md) is an experimental third-party Proton option. Its sample paths above must be checked against your installation. Use a DAV client's discovery view or a Depth 1 PROPFIND on the calendar home to find the exact collection path. Do not use the discovery URL as the collection. A standalone DAV server also works but does not synchronize with Proton automatically.
- Drive uses WebDAV. For example, the [rclone Proton Drive backend](https://rclone.org/protondrive/) is beta. Use a dedicated account and test folder before enabling writes. Configure a remote with rclone config under a trusted user and create a private htpasswd file. Serve only the intended folder with [rclone serve webdav](https://rclone.org/commands/rclone_serve_webdav/). For example, `rclone serve webdav proton:Bot --addr 127.0.0.1:8686 --htpasswd /path/to/private/htpasswd --read-only`. Both rclone and the connector must permit writes to upload. There is no public sharing link or provider ACL tool.
- The DAV client accepts only local HTTP on 127.0.0.1 with an explicit port and Basic auth. It skips proxies and redirects. Only use on a trusted host where other processes cannot impersonate a stopped adapter. Configure dedicated random local passwords. DAV is plaintext on loopback. Keep the adapters running separately.
- list_events optionally uses UTC time bounds. read_event returns iCalendar. list_contacts, search_contacts and read_contact use vCards. Filter support depends on the server. save_event and save_contact accept complete resources with UIDs. Preserve recurrence, attendees, alarms and fields when updating. Calendar writes can send invitations.
- list_files searches filenames in one folder. download_file returns base64. upload_file accepts base64. create_directory and move_file operate within the configured root. File moves and deletes require a confirmed file with a strong ETag. Directory operations are described below. No tool takes a host filesystem path. File and message processing is limited to 5 MiB, and the client may have a smaller response limit.
- Each DAV service independently needs `"write": true` for changes. Updates require the original strong quoted ETag. Without one, PUT requests create-only semantics. Confirm the adapter honors conditional requests before enabling writes. Both `"write": true` and `"delete": true` are required for delete_resource, which checks a listed file and ETag first. Deletion can be permanent. Lists paginate locally over responses up to 5 MiB.

### Additional tools

Upgrade with the [installer](CONNECTOR.md), keep the existing credentials and merge only the desired keys into the corresponding entries under `dav`. This example shows additional settings. Keep the original service URLs, usernames, passwords and permission flags. Reconnect after applying the configuration. `capabilities` shows configured service permissions. MCP tool discovery reflects configuration, while individual requests can still fail if the adapter lacks a feature.

```json
{
  "calendar": {
    "calendars": {"work": "http://127.0.0.1:8080/caldav/principal/calendars/work/"},
    "attendees": ["me@example.org"]
  },
  "drive": {
    "versions_folder": "History",
    "trash_folder": "Recovery",
    "delete_directories": false,
    "shares": {
      "team": {
        "url": "http://127.0.0.1:8687/",
        "username": "publish",
        "password": "REPLACE",
        "write": true,
        "delete": false
      }
    }
  }
}
```

#### Calendar

- Use `list_calendars` to see configured aliases. Pass `calendar` to list, read, save, search, RSVP, check availability or delete an event. The existing URL is `default`. Aliases must use the same loopback origin and inherit the same credentials and permissions.
- `search_events` uses a CalDAV SUMMARY filter. `check_availability` requests a VFREEBUSY report per calendar with UTC start and end such as `20261201T090000Z` and `20261201T170000Z`. Check every relevant calendar. If a report fails, availability remains unknown.
- With writes enabled, `rsvp_event` accepts a resource path, current ETag, configured attendee email and response of `accepted`, `tentative` or `declined`. It updates the master event, preserving exceptions. Scheduling depends on the adapter. Verify delivery before sending a separate email. The attendee list applies to this helper only. Granting general calendar writes also allows full calendar resource edits.

#### Contacts

- `find_duplicate_contacts` returns candidate pairs or sets by email or phone within the requested page. Use up to 100 cards per page. Cross-page matches can be missed. Check identities and original cards before merging.
- `merge_contacts` takes target, source and their respective target_etag and source_etag. It appends distinct ungrouped EMAIL, TEL, ADR and URL lines from the same vCard version. Review other fields manually. The source is retained. Removing it requires a separate approved `delete_resource` call.
- `list_contact_groups` scans a page for vCard 4 groups. `save_contact_group` creates a group from a filename, name and member email addresses. Supplying an existing group ETag replaces the group, retaining its UID. This rewrites custom group fields. Confirm your adapter supports group cards before use. Provider-specific contact labels may differ.

#### Drive

- `search_files` scans names recursively across up to 50 folders and returns at most 100 results. Narrow the folder or query if truncated. `copy_file`, `copy_directory` and `move_directory` require the listed strong ETag, use server-side COPY or MOVE, and refuse overwrite. Directory operations affect entire trees and require an adapter with folder ETags.
- Create the dedicated History and Recovery folders inside the configured root before use. `snapshot_file` saves a copy on demand. `list_file_versions` uses the original path. `restore_file_version` copies the snapshot to an unused destination. `trash_drive_item` moves to Recovery. Remember the source path. `list_drive_trash` and `restore_drive_item` list and move items back. Supply `directory: true` for folders. These are ordinary files in scope of Drive permissions, separate from Proton's native versions and trash. They are not protected backups.
- `delete_directory` requires write, delete and delete_directories flags, a current ETag and the exact directory path repeated as confirm_path. Require explicit approval in the host. A folder ETag might not reflect changes to its children. Deletion can permanently remove all descendants, including new arrivals.
- Sharing requires a separate, dedicated, already-shared DAV destination per audience. Configure recipients and their access through the storage provider in advance. Keep the destination outside the normal Drive root. Use `list_share_destinations` and `list_shared_files` to inspect aliases and files. With both sides writable, `share_file` publishes an approved copy of up to 5 MiB under an unused filename. Everyone with access to that destination may see it. With deletion enabled on both sides, `unshare_file` deletes a named file at the destination using its current ETag. This can remove any file there. Previously downloaded copies remain. These tools cannot change Proton ACLs or generate public links.
