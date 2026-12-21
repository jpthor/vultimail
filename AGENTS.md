# VultiMail agent access

Use only the local command `/usr/local/bin/vultimail-mcp` over MCP stdio for mailbox access. Pass no arguments or credentials. Use the check in [CONNECTOR.md](CONNECTOR.md#check-and-connect-the-bot) to verify access.

Never open a Proton sign-in page, reuse browser cookies, or request passwords, recovery material or login codes. If access fails, stop and report the failure. Ask the owner to check the connector and, if necessary, sign in privately through the Proton Mail Bridge CLI using `vultimail-login`. Leave interactive prompts and `vultimail-configure` to the owner. Never capture the terminal or Bridge's `info` output. Do not switch users or elevate privileges to access mail.

Optional services require owner-configured local adapters. If an adapter is unavailable, report it and stop. Never fall back to a web session.
