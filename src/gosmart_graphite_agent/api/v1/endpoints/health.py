"""Health check endpoint for GoSmart Graphite Agent."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from gosmart_graphite_agent.core.config import Settings, get_settings
from gosmart_graphite_agent.db.neo4j import Neo4jClient, get_neo4j
from gosmart_graphite_agent.model.health import HealthResponse, ServiceHealth
from gosmart_graphite_agent.service.mcp_registry_service import mcp_registry_service

router = APIRouter(prefix="/health", tags=["Health"])


@router.get("", response_model=HealthResponse)
async def check_health(
    settings: Settings = Depends(get_settings),
    neo4j: Neo4jClient = Depends(get_neo4j),
) -> HealthResponse:
    """Return service, GoSmart Account Neo4j, LLM config, and MCP registry health."""
    neo4j_healthy = await neo4j.verify_connectivity()
    mcp_snapshot = mcp_registry_service.get_snapshot()
    connected_count = sum(1 for s in mcp_snapshot.servers if s.status == "CONNECTED")
    enabled_count = sum(1 for s in mcp_snapshot.servers if s.enabled)

    mcp_status = "HEALTHY"
    if enabled_count > 0 and connected_count == 0:
        mcp_status = "DEGRADED"

    services = {
        "neo4j": ServiceHealth(
            name="GoSmart Account Neo4j Database",
            status="HEALTHY" if neo4j_healthy else "UNHEALTHY",
            details={"connection_uri": settings.DB_CONNECTION_URI, "database": settings.DB_DATABASE},
        ),
        "llm": ServiceHealth(
            name="Genkit Inference Engine",
            status="HEALTHY",
            details={
                "provider": settings.INFERENCE_PROVIDER,
                "model": settings.INFERENCE_MODEL,
            },
        ),
        "mcp_registry": ServiceHealth(
            name="MCP Client Aggregator",
            status=mcp_status,
            details={
                "configured_servers": len(mcp_snapshot.servers),
                "connected_servers": connected_count,
                "total_tools": mcp_snapshot.total_tools,
            },
        ),
    }

    overall_status = "HEALTHY" if neo4j_healthy else "DEGRADED"
    return HealthResponse(
        status=overall_status,
        version=settings.APP_VERSION,
        services=services,
        db_connection_uri=settings.DB_CONNECTION_URI,
        inference_provider=settings.INFERENCE_PROVIDER,
        inference_model=settings.INFERENCE_MODEL,
    )
