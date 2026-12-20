from mcp.client import Client

from civic_data_mcp.server import mcp


async def test_list_sources_is_read_only_and_lists_planned_sources() -> None:
    async with Client(mcp) as client:
        tools = (await client.list_tools()).tools
        result = await client.call_tool("list_sources")

    [tool] = [t for t in tools if t.name == "list_sources"]
    assert tool.annotations is not None and tool.annotations.read_only_hint
    assert not result.is_error
    assert result.structured_content is not None
    ids = {s["id"] for s in result.structured_content["result"]}
    assert ids == {"data.gov.sg", "pegelonline"}
