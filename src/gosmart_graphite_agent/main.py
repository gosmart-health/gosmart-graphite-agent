"""FastAPI application entry point for GoSmart.Health Graphite Agent."""

from __future__ import annotations

import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncGenerator

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from gosmart_graphite_agent.actor.mcp_actor import get_mcp_actor, shutdown_mcp_actor
from gosmart_graphite_agent.api.v1.router import api_v1_router
from gosmart_graphite_agent.core.config import get_settings
from gosmart_graphite_agent.core.logging import bind_log_context, clear_log_context, get_logger, setup_logging
from gosmart_graphite_agent.db.neo4j import neo4j_client
from gosmart_graphite_agent.db.schema_loader import SchemaInitializationError, apply_schema_async
from gosmart_graphite_agent.service.mcp_registry_service import mcp_registry_service
from gosmart_graphite_agent.service.user_service import user_service
from gosmart_graphite_agent.web import STATIC_DIR, web_router

logger = get_logger("gosmart_agent.server")


def logo_print() -> None:
    logo = """
 ██████╗  ██████╗ ███████╗███╗   ███╗ █████╗ ██████╗ ████████╗
██╔════╝ ██╔═══██╗██╔════╝████╗ ████║██╔══██╗██╔══██╗╚══██╔══╝
██║  ███╗██║   ██║███████╗██╔████╔██║███████║██████╔╝   ██║
██║   ██║██║   ██║╚════██║██║╚██╔╝██║██╔══██║██╔══██╗   ██║
╚██████╔╝╚██████╔╝███████║██║ ╚═╝ ██║██║  ██║██║  ██║   ██║
 ╚═════╝  ╚═════╝ ╚══════╝╚═╝     ╚═╝╚═╝  ╚═╝╚═╝  ╚═╝   ╚═╝

 █████╗  ██████╗ ███████╗███╗   ██╗████████╗
██╔══██╗██╔════╝ ██╔════╝████╗  ██║╚══██╔══╝
███████║██║  ███╗█████╗  ██╔██╗ ██║   ██║
██╔══██║██║   ██║██╔══╝  ██║╚██╗██║   ██║
██║  ██║╚██████╔╝███████╗██║ ╚████║   ██║
╚═╝  ╚═╝ ╚═════╝ ╚══════╝╚═╝  ╚═══╝   ╚═╝

Copyright (c) 2026, GoSmart Health, Apache 2.0 License
https://gosmart.health
"""
    print(logo)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    """Application lifespan managing structured logging, Neo4j connectivity, MCP actor, and discovery."""
    logo_print()
    setup_logging()
    settings = get_settings()
    logger.info(
        "server_starting",
        app_name=settings.APP_NAME,
        version=settings.APP_VERSION,
        dev_mode=settings.DEV_MODE,
        inference_provider=settings.INFERENCE_PROVIDER,
        inference_model=settings.INFERENCE_MODEL,
        port=settings.PORT,
    )

    try:
        await neo4j_client.connect()
        connected = await neo4j_client.verify_connectivity()
        if connected:
            logger.info(
                "neo4j_connected",
                db_connection=settings.DB_CONNECTION_URI,
                db_database=settings.DB_DATABASE,
            )
            await apply_schema_async(neo4j_client)
            await user_service.ensure_bootstrap_admin(settings=settings)
        elif not settings.DEV_MODE:
            raise ConnectionError(f"Unable to verify Neo4j connectivity at {settings.DB_CONNECTION_URI}")
        else:
            logger.warning("neo4j_offline_dev_mode", db_connection=settings.DB_CONNECTION_URI)
    except SchemaInitializationError as exc:
        logger.critical("schema_initialization_fatal_error", error=str(exc), exc_info=True)
        raise
    except Exception as exc:
        if not settings.DEV_MODE:
            logger.critical("neo4j_init_fatal_error", error=str(exc), exc_info=True)
            raise
        logger.warning("neo4j_init_notice", error=str(exc), dev_mode=True)

    # Start Pykka MCP client actor and load additive MCP server configs (~/.gosmart-health/mcp + local)
    get_mcp_actor()
    mcp_registry_service.reload_configs()
    try:
        snapshot = await mcp_registry_service.refresh_all()
        logger.info(
            "mcp_registry_initialized",
            loaded_files=snapshot.loaded_files,
            configured_servers=len(snapshot.servers),
            total_tools=snapshot.total_tools,
        )
    except Exception as exc:
        logger.warning("mcp_registry_initial_refresh_warning", error=str(exc))

    try:
        yield
    finally:
        logger.info("server_shutting_down", app_name=settings.APP_NAME)
        shutdown_mcp_actor()
        await neo4j_client.close()
        logger.info("server_shutdown_complete")


def create_app() -> FastAPI:
    """FastAPI application factory."""
    settings = get_settings()

    fastapi_app = FastAPI(
        title=settings.APP_NAME,
        version=settings.APP_VERSION,
        description=(
            "GoSmart.Health Graphite Agent — Unified MCP chat workspace powered by Genkit "
            "and shared GoSmart Account Neo4j authentication"
        ),
        lifespan=lifespan,
    )

    @fastapi_app.middleware("http")
    async def structlog_middleware(request: Request, call_next):
        request_id = request.headers.get("X-Request-ID", str(uuid.uuid4()))
        client = request.client
        bind_log_context(
            request_id=request_id,
            http_method=request.method,
            path=request.url.path,
            client_ip=client.host if client is not None else "unknown",
        )
        start_time = time.perf_counter()
        logger.info("http_request_received")
        try:
            response: Response = await call_next(request)
            duration_ms = round((time.perf_counter() - start_time) * 1000, 2)
            logger.info("http_request_finished", status_code=response.status_code, duration_ms=duration_ms)
            response.headers["X-Request-ID"] = request_id
            return response
        except Exception as exc:
            duration_ms = round((time.perf_counter() - start_time) * 1000, 2)
            logger.error("http_request_failed", error=str(exc), duration_ms=duration_ms, exc_info=True)
            raise
        finally:
            clear_log_context()

    fastapi_app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    fastapi_app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    fastapi_app.include_router(api_v1_router, prefix=settings.API_V1_PREFIX)
    fastapi_app.include_router(web_router)

    return fastapi_app


app = create_app()


def run() -> None:
    """Run the FastAPI server via uvicorn."""
    settings = get_settings()
    pkg_dir = str(Path(__file__).resolve().parent)
    src_dir = str(Path(__file__).resolve().parent.parent)
    uvicorn.run(
        "gosmart_graphite_agent.main:app",
        app_dir=src_dir,
        host=settings.HOST,
        port=settings.PORT,
        reload=settings.RELOAD,
        reload_dirs=[pkg_dir] if settings.RELOAD else None,
        log_level=settings.LOG_LEVEL.lower(),
    )


if __name__ == "__main__":
    run()
