"""Server entry point: `uv run civic-data-mcp` serves MCP over stdio."""

from civic_data_mcp.tools import build_server

mcp = build_server()


def main() -> None:
    mcp.run()
