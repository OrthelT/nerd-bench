"""Check the replay through MCP using the Python interpreter created by prepare.py."""

import asyncio
import json
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    server = Path(sys.executable).parents[2] / "local_market.py"
    if not server.exists():
        sys.exit("Run this check with the market virtual environment created by prepare.py.")
    params = StdioServerParameters(command=sys.executable, args=[str(server)])
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()

        async def call(name, **kwargs):
            result = await session.call_tool(name, kwargs)
            if result.isError:
                raise RuntimeError(f"{name} failed: {result.content[0].text}")
            return json.loads(result.content[0].text)

        tools = await session.list_tools()
        assert len(tools.tools) == 16, "Unexpected number of tools"
        freshness = await call("get_freshness")
        stamps = {row["table"]: row["updated_at"] for row in freshness["tables"]}
        assert len(stamps) == 5 and all(t.startswith("2026-11-28") for t in stamps.values())
        doctrines = (await call("list_doctrines"))["doctrines"]
        assert len(doctrines) == 27
        fits = {f["fit_id"] for d in doctrines for f in d["fits"]}
        assert len(fits) == 122
        history = await call("get_market_history", type_id=16273, days=7)
        assert history["summary"]["total_volume"] == 29_846_668
        prices = await call("price_items", items=[{"type_id": 16273}])
        assert prices["items"][0]["local_stock"] == 16_043_593
        print("Replay verified. Found 16 tools and matched snapshot, doctrine, history and stock checks.")


if __name__ == "__main__":
    asyncio.run(main())
