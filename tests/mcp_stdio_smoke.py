"""CI smoke: start the real stdio server and discover its tools."""

from __future__ import annotations

import asyncio
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


EXPECTED = {
    "plan",
    "wallet",
    "instances",
    "images",
    "stock",
    "status",
    "snapshot",
    "create_from_plan",
    "power_on",
    "power_off",
    "release",
}


async def main() -> None:
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "autodl_research_pilot.mcp_server"],
    )
    async with stdio_client(parameters) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            listed = await session.list_tools()
            actual = {tool.name for tool in listed.tools}
            if actual != EXPECTED:
                raise AssertionError(f"MCP tools differ: {sorted(actual)}")
            blocked = await session.call_tool(
                "power_on",
                {"instance_uuid": "pro-fixture", "confirm": True},
            )
            if blocked.isError:
                raise AssertionError("preview-only power_on returned an MCP error")


if __name__ == "__main__":
    asyncio.run(main())
