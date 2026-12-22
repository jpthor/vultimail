"""Optional Vulti MCP source. Only exact, preselected shared entries are eligible."""

import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def validate(source, profile, *, aliases_only=False):
    required = {"command"} if aliases_only else {"command", "proton"}
    if "simplelogin" in profile:
        required.add("simplelogin")
    if set(source) != required or not Path(source["command"]).is_absolute():
        raise ValueError()
    for service in required - {"command"}:
        ref = source[service]
        fields = {"site", "id", "username"}
        if not isinstance(ref, dict):
            raise ValueError()
        if service == "simplelogin" and ref.get("type") == "API key":
            fields = {"id", "key", "type"}
        if set(ref) != fields or any(
            not isinstance(s, str) or not s or s.strip() != s for s in ref.values()
        ):
            raise ValueError()
    if aliases_only:
        return
    if source["proton"]["username"] != profile["username"]:
        raise ValueError()
    if (
        "simplelogin" in source
        and source["simplelogin"]["id"] == source["proton"]["id"]
    ):
        raise ValueError()


async def call(session, name, args):
    reply = await session.call_tool(name, args)
    if reply.isError or len(reply.content) != 1 or reply.content[0].type != "text":
        raise PermissionError()
    return reply.content[0].text


async def approval(session, name, args, rounds):
    # v0.1.22 caps each wait at 50s. Continue only the identical pending ask.
    for _ in range(rounds):
        result = await call(session, name, dict(args, wait_seconds=45))
        if not result.startswith("Still waiting for the owner"):
            return result
        await asyncio.sleep(0.2)
    raise TimeoutError()


async def login(session, ref):
    for attempt in range(2):
        text = await call(session, "vulti_get", {"id": ref["id"]})
        # Vulti appends human-readable instructions after the JSON.
        data, _ = json.JSONDecoder().raw_decode(text.lstrip())
        if ref.get("type") == "API key":
            row, field = data, "secret"
        elif isinstance(data, list) and len(data) == 1:
            row, field = data[0], "password"
        else:
            raise PermissionError()
        if (
            not isinstance(row, dict)
            or any(row.get(k) != v for k, v in ref.items())
            or row.get("pending_change")
        ):
            raise PermissionError()
        if row.get("ask") is True and not attempt:
            reply = await approval(
                session,
                "vulti_need_logins",
                {
                    "logins": [ref["id"]],
                    "purpose": "use",
                    "reason": "Activate the approved persistent VultiMail connection.",
                },
                14,
            )
            if not reply.startswith("Allowed until "):
                raise PermissionError()
            continue
        value = row.get(field)
        if (
            row.get("ask", False) is not False
            or not isinstance(value, str)
            or not value.strip()
        ):
            raise PermissionError()
        return value
    raise PermissionError()


async def current_code(session, ref):
    text = await approval(
        session,
        "vulti_need_code",
        {"site": ref["site"], "username": ref["username"]},
        2,
    )
    reply = json.loads(text)
    if reply.get("username") != ref["username"] or reply.get("remaining", 0) < 3:
        raise PermissionError()
    return reply["code"]


@asynccontextmanager
async def open_source(source):
    params = StdioServerParameters(command=source["command"], args=["mcp"])
    with open(os.devnull, "w") as sink:
        async with (
            stdio_client(params, errlog=sink) as streams,
            ClientSession(*streams) as session,
        ):
            if (await session.initialize()).serverInfo.name != "vulti-agent":
                raise PermissionError()

            async def get(kind):
                if kind == "proton-password":
                    return await login(session, source["proton"])
                if kind == "proton-totp":
                    return await current_code(session, source["proton"])
                if kind == "simplelogin-api-key":
                    return await login(session, source["simplelogin"])
                raise ValueError()

            yield get
