"""REST API endpoints for inspecting and refreshing aggregated downstream MCP servers."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, Request

from gosmart_graphite_agent.core.auth_dependency import get_current_user
from gosmart_graphite_agent.model.mcp_registry import MCPRegistrySnapshot
from gosmart_graphite_agent.service.mcp_registry_service import mcp_registry_service

router = APIRouter(prefix="/mcp", tags=["MCP Registry"])


@router.get("/servers", response_model=MCPRegistrySnapshot)
async def list_mcp_servers(
    _current_user: Dict[str, Any] = Depends(get_current_user),
) -> MCPRegistrySnapshot:
    """Return all additively loaded MCP servers and their cached discovery status/tools."""
    return mcp_registry_service.get_snapshot()


@router.post("/refresh", response_model=MCPRegistrySnapshot)
async def refresh_mcp_servers(
    request: Request,
    _current_user: Dict[str, Any] = Depends(get_current_user),
) -> MCPRegistrySnapshot:
    """Reload ~/.gosmart-health/mcp + local MCP configs and re-discover live server tools."""
    user_jwt = getattr(request.state, "raw_jwt", None)
    return await mcp_registry_service.refresh_all(user_jwt=user_jwt)
