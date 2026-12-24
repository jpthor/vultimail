# What would help Grok next

Items 4–7 are implemented in the [reviewed workflows](WORKFLOWS.md). Items 1–3 remain proposed improvements. The first two would let the agent diagnose a failed invitation without sending another one or asking the owner to open Proton.

| Priority | Question Grok should answer | Scope | Where to build it |
| --- | --- | --- | --- |
| 1 | Can I send an invitation that will work? | Check one requested sender against active addresses and approved senders. Report whether invitations are configured, the expected reply folder exists, the setup host serves the right page and DAV discovery reaches the gateway. Distinguish a parked domain, TLS error, proxy error and unknown status. | VultiMail and VultiDAV. Expose the existing owner-side sender check through a narrow permission. Probe only configured hosts. |
| 2 | Where is this invitation stuck? | List pending invitations, expiry and the last completed step. Distinguish awaiting reply, reply verified locally, registration accepted, Proton connected and first device sync. Resume delivery of the existing signed receipt after a temporary outage. | VultiMail invitation records plus limited status from VultiDAV. Keep existing direct-reply checks and duplicate suppression. |
| 3 | Why is this phone missing contacts or events? | Show the last successful sync per device and collection, progress counts, queue time, next retry and a redacted error category. Separate an initial scan from a stalled one. | VultiDAV on the VPS, with a scoped status tool for the agent. No mailbox changes. |
| 4 | What will this rule catch? | Preview matching counts and a few headers for a selected folder. Flag overlapping or earlier stop rules where known. Offer separate approval to file existing matches. Support pause, resume and reorder without replacing advanced scripts. | VultiMail for review and batch limits. ProtonLite provider for filter actions and search. |
| 5 | Which threads still need a reply? | Exact sender, recipient, attachment and conversation search. Show the latest inbound and outbound messages together. Add reviewed reply-all and scheduled sending with the sender, expanded recipients, timezone and delivery time visible before sending. | The pinned SDK already has message query, reply-all and delivery time parameters. Add scoped provider operations and MCP review. |
| 6 | Can both family members edit the right calendar? | Report the owning address, default calendar, share acceptance, effective access and display colour for each selected calendar. Verify each side separately. Require explicit approval for sharing changes. | ProtonLite for calendar metadata and sharing APIs. VultiMail for permission checks and reconciliation. |
| 7 | Can I undo a contact cleanup? | Build a reviewed batch from existing duplicate candidates, show per-field changes, save a recovery snapshot and report skipped conflicts. Preserve phone numbers exactly as entered. | VultiMail over existing contact and backup tools. |

## Next delivery

Start with a read-only `dav_readiness(sender)` check. [Invitation setup](DAV-INVITES.md) already provides the template and verification key. [Sender refresh](PROTONLITE.md#refresh-approved-senders-without-resetting) already enumerates addresses privately. Reuse those checks and return only the status for the requested sender. Keep the owner in control of changing approvals.

Test inactive and unapproved senders separately. Include a missing reply folder, mismatched setup page, certificate failure, HTTP 502 and successful DAV discovery. A login challenge alone cannot confirm the backend is healthy. Return unknown for checks that could not run. Never send mail, submit a join request, follow an arbitrary URL or return credentials during a readiness check.

For invitation and device status, expose only the requesting operator's permitted accounts. Leave other family members' contacts, events, message bodies, proofs and pairing secrets private. Keep the existing [small VPS concurrency limits](VULTIDAV.md#capacity-and-monitoring) and report cached status without triggering a new scan.
