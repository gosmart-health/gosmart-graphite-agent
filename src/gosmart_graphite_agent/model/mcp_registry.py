"""Pydantic models for additive MCP server discovery, tool metadata, and tool execution traces."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

MCPTransportType = Literal["streamable-http", "sse", "stdio"]
MCPHealthStatus = Literal["CONNECTED", "UNREACHABLE", "DISABLED", "UNKNOWN"]
MCPConfigScope = Literal["home", "local"]
MCPResultFormat = Literal["plain", "markdown", "json"]


class MCPServerConfig(BaseModel):
    """Normalized configuration for a downstream GoSmart MCP server."""

    name: str = Field(..., min_length=1, description="Logical server identifier (e.g. 'gosmart-graphite')")
    transport: MCPTransportType = Field(default="streamable-http", description="MCP transport protocol")
    url: Optional[str] = Field(default=None, description="Remote endpoint URL for streamable-http or sse")
    command: Optional[str] = Field(default=None, description="Executable command for stdio transport")
    args: List[str] = Field(default_factory=list, description="CLI arguments for stdio transport")
    headers: Dict[str, str] = Field(default_factory=dict, description="HTTP headers (supports ${ENV_VAR} expansion)")
    env: Dict[str, str] = Field(default_factory=dict, description="Subprocess env vars for stdio transport")
    description: str = Field(default="", description="Human-readable server description")
    enabled: bool = Field(default=True, description="Whether this MCP server is enabled for discovery and chat")
    forward_user_jwt: bool = Field(
        default=False,
        description="When true, forwards the authenticated user's Bearer JWT to this downstream MCP server",
    )
    source_scope: MCPConfigScope = Field(default="local", description="Originating config layer: 'home' or 'local'")
    source_file: Optional[str] = Field(default=None, description="Resolved path of the config JSON that won merge")

    @property
    def endpoint_label(self) -> str:
        """Compact display string representing the target URL or stdio command."""
        if self.transport == "stdio":
            cmd = self.command or ""
            tail = " ".join(self.args[:2])
            return f"stdio://{cmd} {tail}".strip()
        return self.url or ""


class MCPToolDescriptor(BaseModel):
    """Metadata describing a single tool advertised by a connected MCP server."""

    qualified_name: str = Field(..., description="Namespaced tool name (<server>__<tool>)")
    server_name: str = Field(..., description="Originating MCP server identifier")
    tool_name: str = Field(..., description="Original tool name on the MCP server")
    description: str = Field(default="", description="Tool description for LLM and UI")
    input_schema: Dict[str, Any] = Field(default_factory=dict, description="JSON Schema for tool arguments")


class MCPServerStatus(BaseModel):
    """Live runtime status and discovered tool catalog for a configured MCP server."""

    name: str
    transport: MCPTransportType
    description: str = ""
    enabled: bool = True
    status: MCPHealthStatus = "UNKNOWN"
    source_scope: MCPConfigScope = "local"
    source_file: Optional[str] = None
    endpoint: str = ""
    tool_count: int = 0
    tools: List[MCPToolDescriptor] = Field(default_factory=list)
    error: Optional[str] = None
    last_checked_at: Optional[str] = None


class MCPToolCallTrace(BaseModel):
    """Recorded execution trace of a single MCP tool invocation during a chat turn."""

    server_name: str
    tool_name: str
    qualified_name: str
    arguments: Dict[str, Any] = Field(default_factory=dict)
    status: Literal["ok", "error"] = "ok"
    duration_ms: float = 0.0
    result_preview: Optional[str] = None
    result_format: Optional[MCPResultFormat] = Field(
        default=None,
        description="Detected output format hint ('plain', 'markdown', or 'json') for rendering tool trace previews",
    )
    error: Optional[str] = None


class MCPRegistrySnapshot(BaseModel):
    """Full status snapshot returned by /api/v1/mcp/servers."""

    home_dir: str
    local_dir: str
    local_config_path: str
    loaded_files: List[str] = Field(default_factory=list)
    servers: List[MCPServerStatus] = Field(default_factory=list)
    total_tools: int = 0


__all__ = [
    "MCPTransportType",
    "MCPHealthStatus",
    "MCPConfigScope",
    "MCPResultFormat",
    "MCPServerConfig",
    "MCPToolDescriptor",
    "MCPServerStatus",
    "MCPToolCallTrace",
    "MCPRegistrySnapshot",
]
