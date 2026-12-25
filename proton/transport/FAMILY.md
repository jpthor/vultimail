# Native DAV invitations

An approved invitation lets a family member register a **pending label** by
replying to the bot. Any direct reply within 24 hours counts, including a
blank reply or a reply saying “no”. Ignoring the message declines the
invitation. A registered label grants no account, calendar or device access.
Private enrollment is still required.

## Configure the issuer

Use the private owner configuration directory (`VULTIMAIL_AUTH_DIR`, mode
0700). The owner and worker must allow mail, the chosen sender and sending.
Include INBOX in the owner's folder scope. The connector must issue message
handles to enable verification. Custom folders additionally require the
folders grant. As the owner, create `dav-invitations.json` with mode 0600.

```json
{
  "sender": "bot@example.invalid",
  "origin": "https://family.example.invalid"
}
```

Run `dav_invitation_info` through the connector with that exact sender.
Check the fixed message and the origin. Transfer only its public verification
key to the receiver using a trusted channel. Keep `dav-invitations.sqlite`
private. It holds the Ed25519 signing seed and pending invitations. With no
configuration file the preview reports that invitations are disabled.

## Configure the receiver

Run `vultimail-auth --family-join` as an unprivileged user in a separate
service with `VULTIDAV_FAMILY_DIR` set to the absolute path of a private
0700 directory. Leave `VULTIMAIL_AUTH_DIR` and `VULTIMAIL_AUTH_ENROLL`
unset. Create `family.json` with mode 0600. Replace the example values,
including the public key placeholder.

```json
{
  "port": 5241,
  "origin": "https://family.example.invalid",
  "sender": "bot@example.invalid",
  "public_key": "replace-with-64-hex-digits",
  "accounts": {"existing": "member@example.invalid"}
}
```

List existing labels and addresses under `accounts` or use an empty object.
If the invitation origin differs from the DAV origin, set the optional
`auth` field to the exact HTTPS invitation origin. Restart after changes.
The receiver listens on IPv4 loopback and prints its port. Publish only
`POST /family/join` through the HTTPS reverse proxy on the invitation
origin. Preserve the binary body, Content-Type and Content-Length. Limit the
body to 4096 bytes, rate limit requests and keep proof data out of logs.
Use the [browser setup gateway](../../dav-blood/README.md#private-browser-approval) or serve instructions at the origin root separately.

`.members.sqlite` stores pending labels. Both the issuer and the receiver
use Blood bsqlite and Blood's Ed25519 implementation. The issuer keeps its
signing seed in the private issuer database. The receiver uses the public
key only. Both retain the previous SQLite schemas. Secure any existing databases as mode 0600
before reuse. Both databases must belong to their respective service users.
The receiver counts configured and pending members together, up to 16.
Rechecking the same email returns its existing label.

## Review and verify

1. Obtain explicit approval for the exact recipient, sender, subject and
   invitation text. Invoke `invite_dav_member` once with sender and address.
   The owner reserves the address for 24 hours before attempting delivery.
   A timeout or failed send also leaves that reservation in place.
2. Use metadata from INBOX or the authorized Folders/bot folder. Pass
   `verify_dav_reply` the approved sender and the reply's opaque message ID.
   Verification checks the original sent ID, both addresses, receipt time
   and direct reply headers. A flagged automated response, bounce or list
   message fails verification. Unmarked automated responses can appear
   human. No reply text or attachments are needed.
3. Report the account label only on a verified result. A retry submits the
   same signed receipt. No second message is sent. The administrator must
   handle enrollment privately and confirm the intended account before
   granting access.

`TestDAVInvite` exercises the mock issuer with synthetic mail.
`TestDAVFamily` exercises the isolated loopback receiver with test keys,
including signature failures, expiry, account collisions and capacity.
These tests do not contact a real mail provider or an external HTTPS host.
