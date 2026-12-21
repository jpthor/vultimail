"""Exercise the installed MCP socket and selected mail backend without displaying mail."""
import asyncio
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


suite = sys.argv[1:] == ["--suite"]


async def check():
    params = StdioServerParameters(command="/usr/local/bin/vultimail-mcp")
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()
        tools = (await session.list_tools()).tools
        if not any(t.name == "list_unread_emails" and t.annotations.readOnlyHint for t in tools):
            raise RuntimeError()
        caps = await session.call_tool("capabilities", {"check_services": True} if suite else {})
        if caps.isError:
            raise RuntimeError()
        folder = caps.structuredContent["folders"][0]
        result = await session.call_tool("list_unread_emails", {"folder": folder, "limit": 1})
        if suite:
            pilot = caps.structuredContent.get("backend") == "protonlite"
            if pilot or caps.structuredContent.get("backend") == "hybrid":
                print("Backend", caps.structuredContent["backend"])
            print("Mail", "unavailable" if result.isError else "connected")
            status = caps.structuredContent["status"]
            for name in ("calendar", "contacts", "drive"):
                print(name.title(), status[name])
            print("SimpleLogin", status["simplelogin"])
            for name, state in status.items():
                if name.startswith("protonlite_"):
                    print(name, state)
            return not result.isError and all(
                v == "connected" or ((pilot or k == "simplelogin") and v == "disabled")
                for k, v in status.items()
            )
        if result.isError:
            raise RuntimeError()


try:
    ready = asyncio.run(asyncio.wait_for(check(), timeout=245 if suite else 60))
except Exception:
    sys.exit("Check failed. Ask the owner to check groups, socket, selected backend and configuration. Never use web login.")
if suite:
    sys.exit(0 if ready else 1)
print("MCP handshake and read-only mailbox query passed.")
