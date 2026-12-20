"""The installed `civic-data-mcp` command, over stdio, as Claude Desktop runs it."""

import shutil
import sys
from pathlib import Path

from mcp.client import Client
from mcp.client.stdio import StdioServerParameters

# The console script installed next to this interpreter by `uv sync`.
SCRIPT = shutil.which("civic-data-mcp", path=Path(sys.executable).parent)


async def test_tools_over_stdio() -> None:
    assert SCRIPT, "run `uv sync` to install the civic-data-mcp command"
    async with Client(StdioServerParameters(command=SCRIPT)) as client:
        tools = (await client.list_tools()).tools
        result = await client.call_tool("list_sources", {})  # needs no network

    assert {t.name for t in tools} == {
        "list_sources",
        "list_stations",
        "get_latest",
        "search_datasets",
        "describe_dataset",
    }
    assert not result.is_error and result.structured_content is not None
    assert {s["id"] for s in result.structured_content["result"]} == {"data.gov.sg", "pegelonline"}
