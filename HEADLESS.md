> **Legacy reference.** These instructions describe the [previous implementation](https://github.com/jpthor/vultimail/tree/1952659). The current branch uses the [native installer](native/README.md) and [private enrollment](proton/ENROLLMENT.md). Check [current coverage](native/COVERAGE.md) before using any workflow.

# Headless setup with Vulti MCP

This optional source supports [Vulti v0.1.25 secret keys](https://github.com/vultisig/vulti/blob/v0.1.25/desktop/src/main/kotlin/com/vulti/desktop/agent/AgentMcp.kt) and login entries from the [Vulti v0.1.22 MCP interface](https://github.com/vultisig/vulti/blob/v0.1.22/desktop/src/main/kotlin/com/vulti/desktop/agent/AgentMcp.kt). The generic [owner-side credential helper](ENROLLMENT.md) remains available.

## What runs where

- The bot account (`box`) runs its own paired `vulti-agent mcp` process. VultiMail selects exact shared entries. Ask-first and second-factor approvals still happen on the owner's devices. A Proton CAPTCHA requires a private owner terminal.
- The login owner (`protonbridge`) runs the Proton SDK, stores the encrypted session and enforces the approved scope. It needs no executable or file access under `/home/box`.
- The administrator approves one profile for a 15-minute activation window. After activation, access persists for **all members of vultimail-clients**. The profile hashes and Linux peer UIDs must match before the connector starts Vulti.
- Use this mode only if you trust the bot account with these credentials. The local credential process under `box` receives plaintext values from Vulti and sends them over the connected Unix socket to the owner process. The command reports status only. This does not protect secrets against other software controlling either account or unrestricted sudo. Use an independent owner-side source when the bot account must never receive secrets.

## Existing calendar enrollment

A wildcard selects calendars present at enrollment. To add a later share or change the selected default, use the [private owner refresh](PROTONLITE.md#refresh-calendar-selection-without-resetting). The bot cannot change its own scope.

## Add SimpleLogin to an existing installation

Use this when ProtonLite already has read-write grants and the bot has a paired Vulti agent. This operation uses only the SimpleLogin record. It keeps the existing Proton login, GPG key, service grants and owner enrollment profile. It refuses metadata-only accounts and existing SimpleLogin credentials. For credential replacement use the owner's interactive `vultimail-setup --simplelogin` instead.

1. Update the installed commands from the updated checkout as administrator with `sudo ./install-legacy.sh box --owner protonbridge`. Substitute the current bot and login owner. Skip this step if the updated commands and delegation are already installed. The installer restarts the connector.
2. Share a separate Vulti secret key of type **API key** for SimpleLogin. Keep credentials out of JSON, chat and shell arguments. Close any other Vulti MCP process using this pairing. The same bot-side trust requirements above apply.
3. As the bot, save this profile as `~/.config/vultimail/simplelogin-agent.json` with mode 0600 in a 0700 directory. Use the exact shared record ID and title. The `key` field below is the **title** displayed by Vulti. Never put the API key value in this profile. Use `[]` for alias reads only. The example enables alias creation and toggling. Add `"forwarding"` or `"delete"` only with separate authorization.

```json
{
  "bot": "box",
  "simplelogin": ["write"],
  "vulti": {
    "command": "/home/box/vulti-agent/bin/vulti-agent",
    "simplelogin": {
      "id": "SIMPLELOGIN_RECORD_ID",
      "key": "simplelogin",
      "type": "API key"
    }
  }
}
```

If the bot already has a full read-write `agent.json` containing both SimpleLogin settings, you can use that file instead. Leave `simplelogin-agent.json` absent and change the input filename below to `agent.json`. Only the bot name, Vulti command, SimpleLogin record and alias permissions are used for this approval.

4. The administrator reviews the profile and approves one request for the current account. All members of `vultimail-clients` will have the approved alias access. Use a trusted copy of the reviewed profile as input.

    ```sh
    sudo /usr/local/bin/vultimail-arm --approve --simplelogin < /home/box/.config/vultimail/simplelogin-agent.json
    ```

5. Within 15 minutes the approved bot runs the following command once, without sudo. The owner handles any Vulti approval on their device.

    ```sh
    /usr/local/bin/vultimail-connect --simplelogin
    ```

6. Reconnect MCP clients after the listener restarts. Verify `vultimail-status` reports `SimpleLogin connected` and check `capabilities` with `{"check_services":true}`. On failure stop and have the administrator check the profile and account privately before approving another request. No reset or repeat Proton sign-in is needed to attach aliases.

## Prepare the profile

Install the updated package as an administrator with `sudo ./install-legacy.sh box --owner protonbridge`. The bot must have a paired Vulti agent and Java available. Close any other Vulti MCP process using that pairing during setup. The owner must approve the exact login and services. Do not paste credentials or one-time codes into the profile.

As `box`, save the following as `~/.config/vultimail/agent.json` with mode 0600 inside a private 0700 directory. Adjust the executable path and use the exact shared record ID, site and username. For Ask-first records the owner can find IDs using Vulti's filtered shared list. The first example enables metadata only. For aliases, use the [SimpleLogin example](#one-shot-setup-with-simplelogin) instead.

```json
{
  "bot": "box",
  "username": "owner@example.org",
  "access": "metadata",
  "senders": [],
  "calendars": [],
  "contacts": false,
  "drive": "",
  "totp": true,
  "vulti": {
    "command": "/home/box/vulti-agent/bin/vulti-agent",
    "proton": {
      "id": "EXACT_SHARED_RECORD_ID",
      "site": "proton.me",
      "username": "owner@example.org"
    }
  }
}
```

For all current calendars and the entire Drive tree, set `"access": "read-write"`, supply approved sending addresses in `senders`, and set `"calendars": ["*"]` and `"drive": "/"`. The first returned calendar becomes the default. Calendars added later are excluded.

See [service choices](ENROLLMENT.md#owner-preparation) before opting into read-write access, which includes sending and permanent deletion. To enable SimpleLogin, also specify the top-level `simplelogin` permissions array and a distinct `vulti.simplelogin` record as shown below. Both setup modes also accept legacy login records with exactly `id`, `site` and `username` when the API key is stored in the password field. Omit both settings to disable aliases.

## One-shot setup with SimpleLogin

Choose this profile **before administrator approval**. It replaces the metadata example. The bot runs the same `vultimail-connect` once for both services. There is no interactive SimpleLogin prompt in this flow.

**This grants Proton read-write access, including sending and permanent mail cleanup.** Metadata mode rejects SimpleLogin. This example leaves Calendar, Contacts and Drive off and enables alias creation, enable/disable and reverse aliases. For alias reads only, use `"simplelogin": []`. Forwarding changes and permanent alias deletion require separate `"forwarding"` and `"delete"` permissions.

Use a separate shared Vulti secret key of type **API key**. Replace both IDs, the SimpleLogin key title, Proton site and username, sender and command path with the approved values. Keep secrets out of the JSON. Set `totp` according to the Proton account.

```json
{
  "bot": "box",
  "username": "owner@example.org",
  "access": "read-write",
  "senders": ["owner@example.org"],
  "calendars": [],
  "contacts": false,
  "drive": "",
  "totp": true,
  "simplelogin": ["write"],
  "vulti": {
    "command": "/home/box/vulti-agent/bin/vulti-agent",
    "proton": {
      "id": "PROTON_RECORD_ID",
      "site": "proton.me",
      "username": "owner@example.org"
    },
    "simplelogin": {
      "id": "SIMPLELOGIN_RECORD_ID",
      "key": "simplelogin",
      "type": "API key"
    }
  }
}
```

For an [owner-side helper](ENROLLMENT.md#owner-preparation), omit the entire `vulti` object, retain the top-level permissions array and implement the `simplelogin-api-key` selector.

## Authorize and connect

The administrator reviews the profile, including permissions, before running the next command. Approve only a trusted copy of the exact profile. The bot must not self-approve. Profile JSON is supplied on standard input. There is no new sudoers grant for this command.

    sudo /usr/local/bin/vultimail-arm --approve --service-key < /home/box/.config/vultimail/agent.json

On a fresh account, `--service-key` creates a dedicated GPG key **without a passphrase**. Anyone who obtains the private key and encrypted session can decrypt the session. Protect the owner directory and backups. No existing key is replaced or unlocked. Use `--unlocked-key` instead to require a previously configured, already unlocked key. Both paths test encryption and decryption before arming. A conflicting owner profile, existing session or locked key stops setup.

After approval, Grok runs this once as `box`, without sudo or arguments.

    /usr/local/bin/vultimail-connect

On success follow the [connector check](CONNECTOR.md#check-and-connect-the-bot). If aliases were requested, verify that `vultimail-status` prints `SimpleLogin connected`. A disabled service can still pass the overall check. On refusal or failure stop. The owner should review the profile and Vulti approval status privately. An expired or failed activation needs fresh approval. Never forward credentials to chat.

If Proton requires a CAPTCHA, leave the connection running and follow the [private owner verification steps](ENROLLMENT.md#if-proton-requests-a-captcha). Repeat the private command for each new challenge, up to two per login. The bot cannot complete it.
