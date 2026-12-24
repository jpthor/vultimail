> **Legacy reference.** These instructions describe the [previous implementation](https://github.com/jpthor/vultimail/tree/1952659). The current branch uses the [native installer](native/README.md) and [private enrollment](proton/ENROLLMENT.md). Check [current coverage](native/COVERAGE.md) before using any workflow.

# Agent-triggered enrollment

**Already enrolled?** [Connect SimpleLogin from Vulti](HEADLESS.md#add-simplelogin-to-an-existing-installation) without entering the API key in a terminal or signing in to Proton again.

An owner can authorize a bot to complete first-time sign-in with one command. The bot never answers wizard prompts. No particular password manager is required. Interactive login remains available.

For Vulti running under the bot account, see [headless setup](HEADLESS.md). This optional mode has a different trust boundary.

## Bot instructions

After the owner arms enrollment, run this once as the approved bot without sudo, inputs or credentials.

    /usr/local/bin/vultimail-connect

A successful result means the owner service has signed in, checked the selected services and activated the connection. Follow the [connector check](CONNECTOR.md#check-and-connect-the-bot), discover tools and call `capabilities` with `{"check_services":true}` through the configured MCP command. If enrollment fails, report the status and stop. Do not retry, invoke the helper, ask for secrets or open a login page.

## Owner preparation

Install with an explicit owner, for example `sudo ./install-legacy.sh box --owner protonbridge`. The trusted owner and bot must be distinct. Review [the delegated privileges and upgrade outage](CONNECTOR.md#grok-bot-upgrade-with-a-separate-login-owner). Anyone with unrestricted sudo can access owner files. Remove unrestricted administrative access from the bot before relying on that boundary.

As the trusted owner, create `~/.config/vultimail` with mode 0700. Prepare two files there. The owner must own both regular files. Symlinks are refused.

**agent.json** (0600) records the approved scope. Example for an account with one sending address and a calendar named Work:

```json
{
  "bot": "box",
  "username": "owner@example.org",
  "access": "read-write",
  "senders": ["owner@example.org"],
  "calendars": ["Work"],
  "contacts": true,
  "drive": "Team",
  "totp": true
}
```

- Read-write enables all six system folders, top-level folders and labels, sending and reviewed permanent cleanup. It allows changes and deletion in the selected services. MCP access applies to **every member of vultimail-clients**. Only the named bot can trigger setup.
- Use `"calendars": ["*"]` with read-write access to select all calendars returned at enrollment. The first becomes the default. The saved IDs exclude calendars added later. Alternatively, list unique exact names in default-first order or use `[]` for none. Contacts covers the whole account when enabled.
- Set `"drive": "/"` for the account’s Drive root, specify a relative folder for narrower access, or use `""` to disable Drive. Read-write includes descendants. Item paths must still be relative. Agent setup grants no publication destinations.
- For metadata only, set `access` to `metadata`, use empty senders and select at most one calendar. Mail is limited to INBOX headers and Drive to direct listings.
- Omit `simplelogin` to disable it. For read-write accounts, add `"simplelogin": []` for alias reads or explicitly include any of `"write"`, `"forwarding"`, `"delete"` in that array. SimpleLogin requires its own API key. Its adapter persists that key in the owner's private configuration for future requests.
- The profile accepts no inline credentials, commands or executable paths.

**credential-helper** (0700) is an executable supplied by the owner. VultiMail invokes it directly in the owner directory with exactly one selector as its only argument. Standard input is closed to prompts. On success return one nonempty UTF-8 line of up to 8192 bytes on stdout and exit zero. Exit nonzero to decline. Never log a secret. Output is consumed through a private pipe. Extra lines fail enrollment.

| Selector | When called |
| --- | --- |
| `proton-password` | Once for the configured account |
| `proton-totp` | Only when `totp` is true and Proton challenges for the current six-digit code |
| `simplelogin-api-key` | Only when SimpleLogin is explicitly enabled |

For example, an owner using a preconfigured local password store with single-line values could use the following script. Adapt the paths to the owner's store and account. The TOTP example requires the store's OTP extension.

```sh
#!/bin/sh
set -eu
case "$1" in
  proton-password)     exec /usr/bin/pass show mail/proton-password ;;
  proton-totp)         exec /usr/bin/pass otp mail/proton-otp ;;
  simplelogin-api-key) exec /usr/bin/pass show mail/simplelogin-api-key ;;
  *) exit 1 ;;
esac
```

A keychain, a secrets manager or an owner-side Vulti integration can implement the same interface. Pin the exact entry for each selector and fail on ambiguity or refusal. The helper must work without a terminal. Do not place secrets in arguments, shell history, the profile or bot-visible variables.

## Approve one activation

In a private owner terminal run `vultimail-setup --arm-agent`. Review the exact profile and bot, then select or create a GPG key and unlock it privately. Tell the bot to run the command above. The owner-side listener accepts one request within 15 minutes and checks the caller's Linux UID. Keep the owner session running. Changing the helper or scope invalidates authorization. To withdraw a pending request run `vultimail-setup --disarm-agent`.

The time limit applies to starting enrollment. **Activated access persists** until reset. The encrypted session is stored under the owner's account. If the GPG key locks, the helper declines, or Proton requires an unsupported verification method or a separate mailbox password, enrollment stops. Check the account privately before retrying. A failed activation may have created a remote Proton session. No automatic login retry occurs. For existing sessions, use [private renewal or reset](PROTONLITE.md#restart-and-reset). Enrollment cannot replace an existing session or change its permissions.

## If Proton requests a CAPTCHA

Leave the original `vultimail-connect` process running. The bot reports that Proton verification is required. It receives no verification link. The owner must complete this step personally.

1. In a separate private terminal on the same host, as the configured login owner (for example, `protonbridge`), run `/usr/local/bin/vultimail-setup --verify` without sudo.
2. Open the displayed `https://verify.proton.me/` link privately on your own device. The URL contains a temporary verification token. Keep it out of chat, screenshots, logs and command arguments.
3. After completing the CAPTCHA, answer `y` in the private terminal. The original enrollment resumes. Approve a fresh second-factor request only if prompted for this login.

Proton may request a second CAPTCHA while loading the user record or key salts, even without a TOTP prompt. **For each new CAPTCHA notice, run `vultimail-setup --verify` again** and complete the new link. Keep the same connection running. Each challenge allows up to ten minutes or the remaining Proton challenge lifetime, whichever is shorter. The overall 25-minute login deadline still applies. Cancellation, expiry, a third challenge or a repeat refusal on the same read stops enrollment. A failed attempt requires fresh authorization. Do not run a second connection in parallel.

For enrollment failures, the connector can show an exception type, a safe explanation and traceback locations. It withholds arbitrary provider messages, source lines, local variables and SDK stderr.
