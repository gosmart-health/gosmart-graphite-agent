"""Neo4j async/sync client manager with Neo4j Aura TLS CA bundle support."""

from __future__ import annotations

import asyncio
import logging
import ssl
import threading
from collections.abc import Awaitable, Callable
from typing import Any, AsyncGenerator, Dict, List, LiteralString, Optional, Tuple, TypeVar, cast

from neo4j import (
    AsyncDriver,
    AsyncGraphDatabase,
    Driver,
    GraphDatabase,
    NotificationDisabledClassification,
    NotificationMinimumSeverity,
)

from gosmart_graphite_agent.core.config import Settings, get_settings

logger = logging.getLogger(__name__)
_T = TypeVar("_T")


def _resolve_driver_uri_and_tls(uri: str) -> Tuple[str, Dict[str, Any]]:
    """Build a strict TLS SSLContext combining system/env CAs with certifi for '+s://' URIs."""
    lower_uri = uri.lower()
    if lower_uri.startswith("neo4j+s://"):
        base_uri = "neo4j://" + uri[len("neo4j+s://") :]
    elif lower_uri.startswith("bolt+s://"):
        base_uri = "bolt://" + uri[len("bolt+s://") :]
    else:
        return uri, {}

    try:
        import certifi
    except ImportError:
        return uri, {}

    ssl_context = ssl.create_default_context()
    ssl_context.minimum_version = ssl.TLSVersion.TLSv1_2
    ssl_context.load_verify_locations(cafile=certifi.where())
    return base_uri, {"ssl_context": ssl_context}


class Neo4jClient:
    """Manages Neo4j driver lifecycles and query execution across event loops and threads."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self._explicit_settings = settings
        self._lock = threading.Lock()
        self._async_drivers: Dict[Optional[asyncio.AbstractEventLoop], AsyncDriver] = {}
        self._sync_driver: Optional[Driver] = None

    @property
    def settings(self) -> Settings:
        return self._explicit_settings or get_settings()

    @staticmethod
    def _get_current_loop() -> Optional[asyncio.AbstractEventLoop]:
        try:
            return asyncio.get_running_loop()
        except RuntimeError:
            return None

    def _prune_closed_loops_locked(self) -> None:
        closed_loops = [loop for loop in self._async_drivers if loop is not None and loop.is_closed()]
        for loop in closed_loops:
            self._async_drivers.pop(loop, None)

    def _build_async_driver(self) -> AsyncDriver:
        cfg = self.settings
        logger.info("Initializing Neo4j Async Driver with URI: %s", cfg.DB_CONNECTION_URI)
        password = (
            cfg.DB_PASSWORD.get_secret_value() if hasattr(cfg.DB_PASSWORD, "get_secret_value") else str(cfg.DB_PASSWORD)
        )
        auth = (cfg.DB_USER, password) if password else None
        driver_uri, tls_kwargs = _resolve_driver_uri_and_tls(cfg.DB_CONNECTION_URI)
        return AsyncGraphDatabase.driver(
            driver_uri,
            auth=auth,
            max_connection_lifetime=cfg.DB_MAX_CONNECTION_LIFETIME,
            max_connection_pool_size=cfg.DB_MAX_CONNECTION_POOL_SIZE,
            notifications_min_severity=NotificationMinimumSeverity.WARNING,
            notifications_disabled_classifications=[NotificationDisabledClassification.SCHEMA],
            **tls_kwargs,
        )

    async def connect(self) -> None:
        """Initialize Neo4j async driver for the current event loop."""
        current_loop = self._get_current_loop()
        with self._lock:
            self._prune_closed_loops_locked()
            if current_loop not in self._async_drivers:
                self._async_drivers[current_loop] = self._build_async_driver()

    def get_sync_driver(self) -> Driver:
        """Obtain a synchronous driver (for Pykka threading actors)."""
        with self._lock:
            driver = self._sync_driver
            if driver is None:
                cfg = self.settings
                password = (
                    cfg.DB_PASSWORD.get_secret_value()
                    if hasattr(cfg.DB_PASSWORD, "get_secret_value")
                    else str(cfg.DB_PASSWORD)
                )
                auth = (cfg.DB_USER, password) if password else None
                driver_uri, tls_kwargs = _resolve_driver_uri_and_tls(cfg.DB_CONNECTION_URI)
                driver = GraphDatabase.driver(
                    driver_uri,
                    auth=auth,
                    max_connection_lifetime=cfg.DB_MAX_CONNECTION_LIFETIME,
                    max_connection_pool_size=cfg.DB_MAX_CONNECTION_POOL_SIZE,
                    notifications_min_severity=NotificationMinimumSeverity.WARNING,
                    notifications_disabled_classifications=[NotificationDisabledClassification.SCHEMA],
                    **tls_kwargs,
                )
                self._sync_driver = driver
            return driver

    async def verify_connectivity(self) -> bool:
        """Check whether the Neo4j instance is reachable."""
        try:
            driver = await self.get_async_driver()
            if driver:
                await driver.verify_connectivity()
                return True
        except Exception as exc:
            logger.warning("Neo4j connectivity check failed: %s", exc)
            return False
        return False

    async def get_async_driver(self) -> AsyncDriver:
        """Obtain or initialize the async driver bound to the current event loop."""
        current_loop = self._get_current_loop()
        with self._lock:
            self._prune_closed_loops_locked()
            driver = self._async_drivers.get(current_loop)
            if driver is None:
                driver = self._build_async_driver()
                self._async_drivers[current_loop] = driver
            return driver

    async def execute_query(
        self,
        query: str,
        parameters: Optional[Dict[str, Any]] = None,
        database: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Run a Cypher query and return a list of record dictionaries."""
        driver = await self.get_async_driver()
        target_db = database or self.settings.DB_DATABASE
        async with driver.session(database=target_db) as session:
            result = await session.run(cast(LiteralString, query), parameters or {})
            return [record.data() async for record in result]

    async def read_transaction(
        self,
        transaction_fn: Callable[..., Awaitable[_T]],
        *args: Any,
        database: Optional[str] = None,
        **kwargs: Any,
    ) -> _T:
        """Execute an async unit of work inside a managed Neo4j read transaction."""
        driver = await self.get_async_driver()
        target_db = database or self.settings.DB_DATABASE
        async with driver.session(database=target_db) as session:
            return await session.execute_read(transaction_fn, *args, **kwargs)

    async def close_current_loop_driver(self) -> None:
        """Close and remove only the async driver bound to the current event loop."""
        current_loop = self._get_current_loop()
        with self._lock:
            driver = self._async_drivers.pop(current_loop, None)
        if driver is not None:
            try:
                await driver.close()
            except Exception as exc:
                logger.debug("async_driver_close_warning: %s", exc)

    async def close(self) -> None:
        """Close all open Neo4j driver connections."""
        await self.close_current_loop_driver()
        with self._lock:
            remaining = list(self._async_drivers.items())
            self._async_drivers.clear()
            sync_driver = self._sync_driver
            self._sync_driver = None

        for loop, driver in remaining:
            if loop is not None and loop.is_closed():
                continue
            try:
                await driver.close()
            except Exception as exc:
                logger.debug("async_driver_close_warning: %s", exc)

        if sync_driver is not None:
            try:
                sync_driver.close()
            except Exception as exc:
                logger.debug("sync_driver_close_warning: %s", exc)


neo4j_client = Neo4jClient()


async def get_neo4j() -> AsyncGenerator[Neo4jClient, None]:
    """FastAPI dependency for accessing Neo4j client."""
    yield neo4j_client
