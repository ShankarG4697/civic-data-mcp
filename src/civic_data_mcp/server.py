"""Server entry point: `uv run civic-data-mcp` serves MCP over stdio."""

from mcp.server import MCPServer

from civic_data_mcp import tools

mcp = MCPServer(
    "civic-data-mcp",
    instructions="Read-only access to public civic open data (Singapore, Germany).",
)
tools.register(mcp)


def main() -> None:
    mcp.run()
