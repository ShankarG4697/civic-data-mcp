"""Server entry point: `uv run civic-data-mcp` serves MCP over stdio."""

import os

from civic_data_mcp.tools import build_server

# Set CIVIC_DATA_MCP_WARM_UP=0 to skip the background water-level warm-up (the tests do).
mcp = build_server(warm=os.environ.get("CIVIC_DATA_MCP_WARM_UP") != "0")


def main() -> None:
    mcp.run()
