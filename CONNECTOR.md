# Native connector

Use the [Linux systemd installation guide](native/README.md) and have the
human owner complete [private enrollment](proton/ENROLLMENT.md). A legacy
ProtonLite installation needs the migration procedure first. The bot must
have its own unprivileged Linux account. Do not give it access to the
owner profile, GPG keys, worker configuration, or the owner socket token.

## Check and connect the bot

Use a stdio MCP client with the command `/usr/local/bin/vultimail-mcp`
as the authorized bot. Supply no arguments, credentials or environment
overrides. See [mcp.example.json](mcp.example.json). Use one connection.

1. Initialize the session and call `tools/list`.
2. Call `capabilities` with `{"check_services":true}`. Verify the backend,
   approved scope, folders and optional service status. Treat missing or
   failed checks as unknown availability.
3. Stop on errors or unexpected permissions and refer the owner to the
   installation guide. Do not use mailbox contents as a connectivity test.

This branch supports private owner enrollment. Agent-triggered enrollment,
the old setup wizard and interactive authentication through the bot are
unavailable. Never obtain private login material through chat.

Review [supported operations](native/COVERAGE.md) before requesting a
write. Approval to share one copy does not approve granting access to
an entire folder. Review the effective audience, pending invitations,
destination and exact change before submitting a Drive ACL confirmation.
