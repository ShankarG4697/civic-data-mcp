"""Server entry point: `uv run civic-data-mcp` serves MCP over stdio."""

import os

from civic_data_mcp.tools import build_server

# CIVIC_DATA_MCP_WARM_UP=0 (or false, no, off) skips the background water-level warm-up; the
# tests set it.
OFF = {"0", "false", "no", "off"}
mcp = build_server(warm=os.environ.get("CIVIC_DATA_MCP_WARM_UP", "").strip().lower() not in OFF)


def main() -> None:
    mcp.run()
