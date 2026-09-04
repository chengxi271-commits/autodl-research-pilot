"""CI smoke: start the real stdio server and discover its tools."""

from __future__ import annotations

import asyncio
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


EXPECTED = {
    "plan",
    "auth_status",
    "inspect_workload",
    "calibrate_audition",
    "portfolio_plan",
    "list_resources",
    "inspect_resource",
    "watch_resource",
    "preflight_run",
    "discover",
    "live_plan",
    "wallet",
    "instances",
    "images",
    "stock",
    "elastic_images",
    "deployments",
    "containers",
    "events",
    "status",
    "snapshot",
    "create_from_plan",
    "create_deployment_from_plan",
    "power_on",
    "power_off",
    "release",
    "save_image",
    "expand_pro_disk",
    "expand_pro_disk",
    "stop_deployment",
    "stop_container",
    "delete_deployment",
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
            preview = await session.call_tool(
                "power_on",
                {"instance_uuid": "pro-fixture", "confirm": False},
            )
            if preview.isError:
                raise AssertionError("power_on preview returned an MCP error")


if __name__ == "__main__":
    asyncio.run(main())
