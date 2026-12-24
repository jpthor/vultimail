# Native Drive sharing and file versions

The authenticated owner implements the seven Drive sharing and versioning
operations in the [MCP catalog](../../blood/catalog.blood). Sharing publishes
a new encrypted copy in an existing dedicated shared folder. Versioning
uses the VultiMail snapshot directory. These workflows leave Proton ACLs,
public links and the provider's internal revision history unchanged.

## Owner policy

The [owner policy](../AUTHENTICATED.md) and worker configuration each need
the relevant grants. Both `shares` and `tree_write` require `tree`,
`download`, `upload` and `file_edit`. Grant them independently. Membership
and audience management are owner responsibilities.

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

## Versions

`snapshot_file` validates the reviewed source and creates a timestamped,
randomly named copy under `VultiMail Versions`, creating the folder if
needed. `list_file_versions` filters those copies by the digest of the
original relative path. The path digest matches the earlier provider's
JSON quoting, including non-ASCII paths. `restore_file_version` requires a
reviewed snapshot and an unused path outside the versions folder. The
snapshot is retained. File operations on the normal tree can still change
these copies, so use independent backups for long-term retention.

## Limits and validation

Files must be nonempty and at most 5 MiB. The owner processes at most 49
encrypted blocks per download. Each listing page returns up to 50 items.
ETags expire on owner restart. Provider changes can race the final check
and write. A failed upload can leave a partial draft. Inspect the result
before any retry.

Blood verification explores all 64 combinations of the six Drive grants
and all 384 single-grant changes. The synthetic encrypted integration
tests cover listing, publication, rejection of stale handles and unsafe
paths, removal, snapshots and restoration to a new file. Live Proton
interoperability remains unverified.
