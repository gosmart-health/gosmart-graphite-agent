"""Pykka ThreadingActor managing background MCP client discovery and tool invocations."""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

import pykka
from mcp.client.session import ClientSession
from mcp.client.sse import sse_client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

from gosmart_graphite_agent.core.logging import get_logger
from gosmart_graphite_agent.core.security import resolve_env_placeholders
from gosmart_graphite_agent.model.mcp_registry import (
    MCPServerConfig,
    MCPServerStatus,
    MCPToolDescriptor,
)

logger = get_logger("gosmart_agent.mcp_actor")


def _build_effective_headers(server: MCPServerConfig, user_jwt: Optional[str]) -> Dict[str, str]:
    """Expand ${ENV_VAR} placeholders in configured headers and attach optional user JWT pass-through."""
    headers: Dict[str, str] = {}
    for key, raw_val in (server.headers or {}).items():
        resolved, had_missing = resolve_env_placeholders(str(raw_val))
        if resolved and not had_missing:
            headers[key] = resolved
    if server.forward_user_jwt and user_jwt and "Authorization" not in headers and "authorization" not in headers:
        headers["Authorization"] = f"Bearer {user_jwt}"
    return headers


def _build_effective_env(server: MCPServerConfig) -> Dict[str, str]:
    """Merge inherited environment with expanded stdio server env overrides."""
    merged = dict(os.environ)
    for key, raw_val in (server.env or {}).items():
        resolved, had_missing = resolve_env_placeholders(str(raw_val))
        if resolved and not had_missing:
            merged[key] = resolved
    return merged


@asynccontextmanager
async def _open_mcp_session(
    server: MCPServerConfig,
    *,
    timeout: float,
    user_jwt: Optional[str] = None,
) -> AsyncIterator[ClientSession]:
    """Open an initialized MCP ClientSession over streamable-http, sse, or stdio."""
    headers = _build_effective_headers(server, user_jwt)

    if server.transport == "streamable-http":
        if not server.url:
            raise ValueError(f"MCP server '{server.name}' uses streamable-http without a 'url'.")
        http_client = create_mcp_http_client(headers=headers or None)
        async with http_client:
            async with streamable_http_client(server.url, http_client=http_client) as streams:
                read_stream, write_stream, *_ = streams
                async with ClientSession(read_stream, write_stream) as session:
                    await asyncio.wait_for(session.initialize(), timeout=timeout)
                    yield session
        return

    if server.transport == "sse":
        if not server.url:
            raise ValueError(f"MCP server '{server.name}' uses sse without a 'url'.")
        async with sse_client(
            server.url,
            headers=headers or None,
            timeout=timeout,
            sse_read_timeout=max(timeout, 30.0),
        ) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await asyncio.wait_for(session.initialize(), timeout=timeout)
                yield session
        return

    if server.transport == "stdio":
        if not server.command:
            raise ValueError(f"MCP server '{server.name}' uses stdio without a 'command'.")
        params = StdioServerParameters(
            command=server.command,
            args=list(server.args or []),
            env=_build_effective_env(server),
        )
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await asyncio.wait_for(session.initialize(), timeout=timeout)
                yield session
        return

    raise ValueError(f"Unsupported MCP transport '{server.transport}' for server '{server.name}'.")


def _item_mime_type(item: Any) -> str:
    """Extract lowercase MIME type from an MCP content item or embedded resource, if present."""
    mime = getattr(item, "mimeType", None) or getattr(item, "mime_type", None)
    if not mime:
        resource = getattr(item, "resource", None)
        if resource is not None:
            mime = getattr(resource, "mimeType", None) or getattr(resource, "mime_type", None)
    return str(mime).strip().lower() if mime else ""


def _extract_tool_result_payload(call_result: Any) -> Tuple[Any, bool]:
    """Normalize an MCP CallToolResult into a JSON-friendly payload plus is_error flag."""
    is_error = bool(getattr(call_result, "isError", False))
    structured = getattr(call_result, "structuredContent", None)
    if structured is not None:
        return structured, is_error

    content_items = getattr(call_result, "content", None) or []
    texts: List[str] = []
    other: List[Any] = []
    for item in content_items:
        text = getattr(item, "text", None)
        if not isinstance(text, str):
            resource = getattr(item, "resource", None)
            res_text = getattr(resource, "text", None) if resource is not None else None
            if isinstance(res_text, str):
                text = res_text
        if isinstance(text, str):
            texts.append(text)
        elif hasattr(item, "model_dump"):
            other.append(item.model_dump())
        else:
            other.append(str(item))

    if len(texts) == 1 and not other:
        raw_text = texts[0].strip()
        if raw_text.startswith("{") or raw_text.startswith("["):
            try:
                return json.loads(raw_text), is_error
            except json.JSONDecodeError:
                pass
        return raw_text, is_error

    if len(texts) > 1 and not other:
        parsed_items: List[Any] = []
        all_json_dicts = True
        for raw_item in texts:
            stripped = raw_item.strip()
            if not (stripped.startswith("{") and stripped.endswith("}")):
                all_json_dicts = False
                break
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                all_json_dicts = False
                break
            if not isinstance(parsed, dict):
                all_json_dicts = False
                break
            parsed_items.append(parsed)
        if all_json_dicts and parsed_items:
            return parsed_items, is_error
        return "\n".join(texts), is_error

    if texts and not other:
        parsed_items: List[Any] = []
        all_json_dicts = True
        for raw in texts:
            stripped = raw.strip()
            if not stripped.startswith("{"):
                all_json_dicts = False
                break
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError:
                all_json_dicts = False
                break
            if not isinstance(obj, dict):
                all_json_dicts = False
                break
            parsed_items.append(obj)
        if all_json_dicts and parsed_items:
            return parsed_items, is_error
        return "\n".join(texts), is_error

    if texts or other:
        return {"text": "\n".join(texts), "items": other}, is_error

    return {"ok": not is_error}, is_error


def _detect_result_format(call_result: Any, payload: Any) -> Optional[str]:
    """Detect explicit MCP format hints ('markdown' or 'json') from CallToolResult metadata and payload."""
    if getattr(call_result, "structuredContent", None) is not None:
        return "json"
    content_items = getattr(call_result, "content", None) or []
    for item in content_items:
        mime = _item_mime_type(item)
        if "markdown" in mime or mime in {"text/x-markdown", "text/md"}:
            return "markdown"
    if isinstance(payload, (dict, list)):
        return "json"
    return None


class MCPClientActor(pykka.ThreadingActor):
    """Background Pykka actor isolating MCP client network/subprocess I/O on a dedicated event loop."""

    def __init__(self) -> None:
        super().__init__()
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def on_start(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        logger.info("mcp_client_actor_started")

    def on_stop(self) -> None:
        if self._loop is not None:
            try:
                self._loop.close()
            except Exception:
                pass
            self._loop = None
        logger.info("mcp_client_actor_stopped")

    async def _discover_async(
        self,
        server: MCPServerConfig,
        timeout: float,
        user_jwt: Optional[str],
    ) -> MCPServerStatus:
        checked_at = datetime.now(timezone.utc).isoformat()
        if not server.enabled:
            return MCPServerStatus(
                name=server.name,
                transport=server.transport,
                description=server.description,
                enabled=False,
                status="DISABLED",
                source_scope=server.source_scope,
                source_file=server.source_file,
                endpoint=server.endpoint_label,
                last_checked_at=checked_at,
            )

        try:
            async with _open_mcp_session(server, timeout=timeout, user_jwt=user_jwt) as session:
                listed = await asyncio.wait_for(session.list_tools(), timeout=timeout)
                raw_tools = getattr(listed, "tools", None) or []
                tools: List[MCPToolDescriptor] = []
                for tool in raw_tools:
                    t_name = str(getattr(tool, "name", ""))
                    if not t_name:
                        continue
                    schema = getattr(tool, "inputSchema", None) or getattr(tool, "input_schema", None) or {}
                    tools.append(
                        MCPToolDescriptor(
                            qualified_name=f"{server.name}__{t_name}",
                            server_name=server.name,
                            tool_name=t_name,
                            description=str(getattr(tool, "description", "") or ""),
                            input_schema=dict(schema) if isinstance(schema, dict) else {},
                        )
                    )
            return MCPServerStatus(
                name=server.name,
                transport=server.transport,
                description=server.description,
                enabled=True,
                status="CONNECTED",
                source_scope=server.source_scope,
                source_file=server.source_file,
                endpoint=server.endpoint_label,
                tool_count=len(tools),
                tools=tools,
                last_checked_at=checked_at,
            )
        except Exception as exc:
            logger.warning(
                "mcp_server_discovery_failed", server=server.name, endpoint=server.endpoint_label, error=str(exc)
            )
            return MCPServerStatus(
                name=server.name,
                transport=server.transport,
                description=server.description,
                enabled=True,
                status="UNREACHABLE",
                source_scope=server.source_scope,
                source_file=server.source_file,
                endpoint=server.endpoint_label,
                error=str(exc),
                last_checked_at=checked_at,
            )

    async def _call_tool_async(
        self,
        server: MCPServerConfig,
        tool_name: str,
        arguments: Dict[str, Any],
        timeout: float,
        user_jwt: Optional[str],
    ) -> Dict[str, Any]:
        started = time.perf_counter()
        try:
            async with _open_mcp_session(server, timeout=timeout, user_jwt=user_jwt) as session:
                result = await asyncio.wait_for(
                    session.call_tool(tool_name, arguments=arguments or {}),
                    timeout=timeout,
                )
            payload, is_error = _extract_tool_result_payload(result)
            result_format = _detect_result_format(result, payload)
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            return {
                "ok": not is_error,
                "payload": payload,
                "result_format": result_format,
                "duration_ms": duration_ms,
                "error": str(payload) if is_error else None,
            }
        except Exception as exc:
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            logger.warning("mcp_tool_call_failed", server=server.name, tool=tool_name, error=str(exc))
            return {
                "ok": False,
                "payload": None,
                "duration_ms": duration_ms,
                "error": str(exc),
            }

    def on_receive(self, message: Dict[str, Any]) -> Any:
        msg_type = message.get("type")
        if msg_type == "PING":
            return {"status": "alive"}
        if self._loop is None:
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)

        if msg_type == "DISCOVER":
            return self._loop.run_until_complete(
                self._discover_async(
                    server=message["server"],
                    timeout=float(message.get("timeout", 30.0)),
                    user_jwt=message.get("user_jwt"),
                )
            )

        if msg_type == "CALL_TOOL":
            return self._loop.run_until_complete(
                self._call_tool_async(
                    server=message["server"],
                    tool_name=str(message["tool_name"]),
                    arguments=dict(message.get("arguments") or {}),
                    timeout=float(message.get("timeout", 30.0)),
                    user_jwt=message.get("user_jwt"),
                )
            )

        raise ValueError(f"Unsupported MCPClientActor message type: {msg_type!r}")


_actor_lock = threading.Lock()
_mcp_actor_ref: Optional[pykka.ActorRef] = None


def get_mcp_actor() -> pykka.ActorRef:
    """Return the singleton running MCPClientActor reference, starting it lazily if needed."""
    global _mcp_actor_ref
    with _actor_lock:
        if _mcp_actor_ref is None or not _mcp_actor_ref.is_alive():
            _mcp_actor_ref = MCPClientActor.start()
        return _mcp_actor_ref


def shutdown_mcp_actor() -> None:
    """Gracefully stop the singleton MCPClientActor if running."""
    global _mcp_actor_ref
    with _actor_lock:
        if _mcp_actor_ref is not None:
            try:
                if _mcp_actor_ref.is_alive():
                    _mcp_actor_ref.stop()
            except Exception:
                pass
            _mcp_actor_ref = None
