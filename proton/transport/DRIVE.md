# Native Drive sharing and file versions

The authenticated owner implements Drive membership, copy sharing and versioning
operations in the [MCP catalog](https://github.com/jpthor/vultimail/blob/a8c6253/blood/catalog.blood). Sharing publishes
a new encrypted copy in an existing dedicated shared folder. Versioning
uses the VultiMail snapshot directory. Direct access control has its own
grant. Public links and provider revision history remain unchanged.

## Owner policy

The [owner policy](../AUTHENTICATED.md) and worker configuration each need
the relevant grants. Both `shares` and `tree_write` require `tree`,
`download`, `upload` and `file_edit`. Grant them independently. Owner approval is
required for each audience change.

An example fragment for a private folder and a separately shared folder
is shown below. Configure only the alias and exact destination that the
owner has approved.

```json
{
  "drive_root": "Private/Projects",
  "drive_grants": ["tree", "download", "upload", "file_edit", "tree_write", "shares"],
  "drive_shares": {"team": "Published/Team"}
}
```

Omit `drive_shares` when `shares` is disabled. With sharing enabled,
choose a private subtree instead of the entire account root. The owner
accepts 1–32 aliases, each 1–64 ASCII letters or digits. Each target must
be separate from the private tree and all other targets. The owner checks
case-folded names for overlaps. All paths are relative to the primary
Drive share. Only aliases are returned by `list_share_destinations`.

## Sharing

1. Review the source from `list_files` or `search_files` and record its
   exact relative path and ETag. Inspect the existing destination with
   `list_shared_files`. Confirm the audience, alias, filename and exact
   source with the owner before publication. The owner must verify the
   current audience in Proton. A configured path alone cannot prove who
   has access.
2. `share_file` rechecks the source handle, downloads the reviewed revision
   and uploads a fresh encrypted copy. Existing names are refused. Review
   the destination again after the write. Future source changes do not
   update the published copy.
3. For removal, obtain approval for the exact published copy. Use the ETag
   from `list_shared_files` with `unshare_file`. The owner checks the alias,
   parent, link, filename and active revision before moving the copy to
   Trash. Anyone who already downloaded it can keep it.

## Direct access control

The owner can enable the separate `acl` grant in both policies in addition
to `shares` and its prerequisites. It allows the bot to review and change
membership for every configured alias. Each target must already be the
root of a standard share owned by the active address. Granting access may
expose **all existing and future files under that folder**.

1. Use `list_drive_acl` with the approved `destination` alias. Check the owner,
   members, pending invitations and number of public links. Link secrets
   are excluded. Check other access paths separately, including inherited
   access and public links.
2. Call `manage_drive_acl` with the same destination, the exact `email`, and
   an `action` of `grant`, `change` or `revoke`. Choose `viewer` or `editor` as
   the `role` for grants and changes. Omit role for revocation. A grant
   sends an invitation upon confirmation. The preview identifies the
   invitation type and the complete directly listed audience. No request
   may change the owner's own access, an administrator or an ambiguous entry.
3. Obtain explicit owner approval for that exact preview and invitation,
   then repeat the request with its single-use `confirmation` within five
   minutes. A new review or listing clears the pending approval. Changes
   to the share, target key, audience, role or invitation type invalidate
   confirmation. Each write is submitted once. Re-list to verify the
   outcome, especially after any error. There is no atomic provider-side
   compare-and-swap and revocation cannot recall downloaded files.

The [Drive API client](https://github.com/ProtonDriveApps/sdk/blob/main/client/js/src/internal/sharing/apiService.ts)
defines separate member and invitation routes. The native owner uses the
[Drive signing contexts](https://github.com/ProtonDriveApps/sdk/blob/main/client/js/src/crypto/driveCrypto.ts)
for both Proton and external invitations. External invitations require
explicit external classification and an empty key list. The owner checks
the share passphrase signature and uses the provider's returned public key
for internal invitations. It does not independently verify key transparency.
Creating a share or public link and transferring ownership are unsupported.

## Versions

`snapshot_file` validates the reviewed source and creates a timestamped,
randomly named copy under `VultiMail Versions`, creating the folder if
needed. `list_file_versions` filters those copies by the digest of the
original relative path. The path digest matches the earlier provider's
JSON quoting, including non-ASCII paths. `restore_file_version` requires a
reviewed snapshot and an unused path outside the versions folder. The
snapshot is retained. File operations on the normal tree can still change
these copies, so use independent backups for long-term retention.

## Tree management

With `tree_write`, review the exact path, type and ETag before moving,
copying or deleting a file or directory. `copy_directory` accepts at most
100 descendants, subject to the file limits below. Targets must be unused.
Replacing a file using `upload_file` with an ETag moves the reviewed link
into `VultiMail Versions` first. These steps are independent writes. A
failure can leave a partial copy or only the original in Versions. Inspect
the affected paths before taking further action.

`trash_drive_item` moves an item into `VultiMail Recovery`. Review it with
`list_drive_trash` before using `restore_drive_item` to move it back to an
unused path. `trash_file` still sends files to provider Trash.
`delete_resource` and `delete_directory` request permanent deletion. Get
explicit approval for the entire tree and repeat its exact path in
`confirm_path`. A directory ETag identifies the directory and does not
guard against concurrent changes to its descendants.

For a volume-backed primary share, the owner first moves the reviewed link
to Proton Trash. Only a matching successful acknowledgement permits the
second request, which permanently deletes that same link. No request empties
Trash. If a step fails, inspect the original folder and Proton Trash before
taking further action. The private VultiMail Recovery folder is separate.
Shares without a volume ID use the direct folder endpoint.

## Limits and validation

Uploads must be nonempty and at most 5 MiB. The owner processes at most 999
encrypted blocks per download with a 5 MiB total limit. Each listing page returns up to 50 items.
ETags expire on owner restart. Provider changes can race the final check
and write. A failed upload can leave a partial draft. Inspect the result
before any retry.

Blood verification explores all 128 combinations of the seven Drive grants
and all 896 single-grant changes. The synthetic encrypted integration
tests cover listing, publication, rejection of stale handles and unsafe
paths, removal, snapshots and restoration to a new file. The Go mock suite
checks ACL changes, stale approvals, replay, administrator protection
and invitation signatures. Live Proton
interoperability remains unverified.
