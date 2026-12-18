"""Aggregate API v1 router."""

from __future__ import annotations

from fastapi import APIRouter

from gosmart_graphite_agent.api.v1.endpoints import auth, chat, health, mcp

api_v1_router = APIRouter()
api_v1_router.include_router(health.router)
api_v1_router.include_router(auth.router)
api_v1_router.include_router(mcp.router)
api_v1_router.include_router(chat.router)
