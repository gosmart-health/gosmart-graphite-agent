"""Health check response schemas."""

from __future__ import annotations

from typing import Any, Dict, Optional

from pydantic import BaseModel, Field


class ServiceHealth(BaseModel):
    """Health details for a single subsystem (Neo4j, LLM, MCP aggregator)."""

    name: str
    status: str = Field(description="HEALTHY, DEGRADED, or UNHEALTHY")
    details: Optional[Dict[str, Any]] = None


class HealthResponse(BaseModel):
    """Aggregated health check payload returned by GET /api/v1/health."""

    status: str = Field(description="Overall status: HEALTHY, DEGRADED, or UNHEALTHY")
    version: str
    services: Dict[str, ServiceHealth]
    db_connection_uri: str
    inference_provider: str
    inference_model: str
