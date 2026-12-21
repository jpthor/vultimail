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
        if not tools or not all(tool.annotations.readOnlyHint for tool in tools):
            raise RuntimeError()
        result = await session.call_tool("list_unread_emails", {"limit": 1})
        if result.isError:
            raise RuntimeError()


try:
    asyncio.run(asyncio.wait_for(check(), timeout=45))
except Exception:
    sys.exit("Check failed. Verify group membership, socket listener, Bridge and configuration.")
print("MCP handshake and read-only INBOX query passed.")
