"""MCP tools. Every tool is read-only: no tool writes to any upstream system."""

from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True)


class SourceInfo(BaseModel):
    id: str
    country: str
    description: str
    status: str


# Placeholder catalogue until the adapters land; then this is built from the registered sources.
SOURCES = [
    SourceInfo(
        id="data.gov.sg",
        country="SG",
        description="Singapore real-time weather and air quality",
        status="planned",
    ),
    SourceInfo(
        id="pegelonline",
        country="DE",
        description="German federal waterways water levels",
        status="planned",
    ),
]


def register(mcp: MCPServer) -> None:
    @mcp.tool(annotations=READ_ONLY.model_copy(update={"open_world_hint": False}))
    def list_sources() -> list[SourceInfo]:
        """List the open-data sources this server knows about and their status."""
        return SOURCES
