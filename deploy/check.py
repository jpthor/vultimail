"""Exercise the installed MCP socket and IMAP without displaying mail."""
import asyncio
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def check():
    params = StdioServerParameters(command="/usr/local/bin/vultimail-mcp")
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()
        tools = (await session.list_tools()).tools
        if not any(t.name == "list_unread_emails" and t.annotations.readOnlyHint for t in tools):
            raise RuntimeError()
        caps = await session.call_tool("capabilities", {})
        if caps.isError:
            raise RuntimeError()
        folder = caps.structuredContent["folders"][0]
        result = await session.call_tool("list_unread_emails", {"folder": folder, "limit": 1})
        if result.isError:
            raise RuntimeError()


try:
    asyncio.run(asyncio.wait_for(check(), timeout=45))
except Exception:
    sys.exit("Check failed. Ask the owner to check groups, socket, Bridge CLI and configuration. Never use web login.")
print("MCP handshake and read-only mailbox query passed.")
