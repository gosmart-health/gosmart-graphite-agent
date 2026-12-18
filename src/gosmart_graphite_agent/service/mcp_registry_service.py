"""Additive MCP server registry service loading ~/.gosmart-health/mcp/*.json + local overrides."""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union
from urllib.parse import urlsplit

from gosmart_graphite_agent.actor.mcp_actor import get_mcp_actor
from gosmart_graphite_agent.core.config import Settings, get_settings
from gosmart_graphite_agent.core.logging import get_logger
from gosmart_graphite_agent.model.mcp_registry import (
    MCPConfigScope,
    MCPRegistrySnapshot,
    MCPServerConfig,
    MCPServerStatus,
    MCPToolDescriptor,
    MCPTransportType,
)

logger = get_logger("gosmart_agent.mcp_registry")

DiscoverServerFn = Callable[[MCPServerConfig, float, Optional[str]], Union[MCPServerStatus, Awaitable[MCPServerStatus]]]
CallToolFn = Callable[
    [MCPServerConfig, str, Dict[str, Any], float, Optional[str]],
    Union[Dict[str, Any], Awaitable[Dict[str, Any]]],
]


def _infer_transport(raw: Dict[str, Any]) -> MCPTransportType:
    explicit = str(raw.get("transport") or raw.get("type") or "").strip().lower()
    if explicit in {"streamable-http", "streamable_http", "http"}:
        return "streamable-http"
    if explicit == "sse":
        return "sse"
    if explicit == "stdio":
        return "stdio"
    if raw.get("command"):
        return "stdio"
    url = str(raw.get("url") or raw.get("serverUrl") or raw.get("httpUrl") or "").strip().lower()
    url_path = urlsplit(url).path.rstrip("/")
    if url_path.endswith("/sse") or "/mcp-sse" in url_path:
        return "sse"
    return "streamable-http"


def _parse_server_entry(
    name: str,
    raw: Dict[str, Any],
    *,
    scope: MCPConfigScope,
    source_file: str,
) -> Optional[MCPServerConfig]:
    if not isinstance(raw, dict):
        return None

    url = raw.get("url") or raw.get("serverUrl") or raw.get("httpUrl")
    command = raw.get("command")
    transport = _infer_transport(raw)

    if transport in {"streamable-http", "sse"} and not url:
        logger.warning("mcp_server_entry_missing_url", server=name, source_file=source_file)
        return None
    if transport == "stdio" and not command:
        logger.warning("mcp_server_entry_missing_command", server=name, source_file=source_file)
        return None

    raw_args = raw.get("args") or []
    args = [str(a) for a in raw_args] if isinstance(raw_args, list) else []
    raw_headers = raw.get("headers") or {}
    headers = {str(k): str(v) for k, v in raw_headers.items()} if isinstance(raw_headers, dict) else {}
    raw_env = raw.get("env") or {}
    env = {str(k): str(v) for k, v in raw_env.items()} if isinstance(raw_env, dict) else {}

    return MCPServerConfig(
        name=name.strip(),
        transport=transport,
        url=str(url).strip() if url else None,
        command=str(command).strip() if command else None,
        args=args,
        headers=headers,
        env=env,
        description=str(raw.get("description") or "").strip(),
        enabled=bool(raw.get("enabled", True)),
        forward_user_jwt=bool(raw.get("forward_user_jwt", False)),
        source_scope=scope,
        source_file=source_file,
    )


def _extract_servers_mapping(payload: Any) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    if isinstance(payload.get("mcpServers"), dict):
        return payload["mcpServers"]
    if isinstance(payload.get("servers"), dict):
        return payload["servers"]
    return {k: v for k, v in payload.items() if isinstance(v, dict)}


def load_additive_mcp_configs(
    *,
    home_dir: Union[str, Path],
    local_dir: Union[str, Path],
    local_config_path: Union[str, Path],
) -> Tuple[Dict[str, MCPServerConfig], List[str]]:
    """Load MCP server configs additively: home directory first, then local files taking precedence.

    Resolution order (later files override matching server names while retaining non-overlapping servers):
      1. ``<home_dir>/*.json`` (sorted lexicographically, e.g. ``~/.gosmart-health/mcp/*.json``)
      2. ``<local_dir>/*.json`` (sorted lexicographically, e.g. ``./.gosmart-health/mcp/*.json``)
      3. ``<local_config_path>`` (e.g. ``./mcp_servers.json``)
    """
    candidates: List[Tuple[Path, MCPConfigScope]] = []

    resolved_home = Path(home_dir).expanduser()
    if resolved_home.name == "mcp":
        parent_home_file = resolved_home.parent / "mcp_servers.json"
        if parent_home_file.is_file():
            candidates.append((parent_home_file.resolve(), "home"))
    if resolved_home.is_dir():
        for json_file in sorted(resolved_home.glob("*.json")):
            if json_file.is_file():
                candidates.append((json_file.resolve(), "home"))
    elif resolved_home.is_file():
        candidates.append((resolved_home.resolve(), "home"))

    resolved_local_dir = Path(local_dir).expanduser()
    if resolved_local_dir.name == "mcp":
        parent_local_file = resolved_local_dir.parent / "mcp_servers.json"
        if parent_local_file.is_file():
            candidates.append((parent_local_file.resolve(), "local"))
    if resolved_local_dir.is_dir():
        for json_file in sorted(resolved_local_dir.glob("*.json")):
            if json_file.is_file():
                candidates.append((json_file.resolve(), "local"))

    resolved_local_file = Path(local_config_path).expanduser()
    if resolved_local_file.is_file():
        candidates.append((resolved_local_file.resolve(), "local"))

    merged: Dict[str, MCPServerConfig] = {}
    loaded_files: List[str] = []
    seen_paths: set[str] = set()

    for file_path, scope in candidates:
        path_str = str(file_path)
        if path_str in seen_paths:
            continue
        seen_paths.add(path_str)
        try:
            raw_payload = json.loads(file_path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("mcp_config_parse_failed", file=path_str, error=str(exc))
            continue

        loaded_files.append(path_str)
        servers_map = _extract_servers_mapping(raw_payload)
        for server_name, raw_entry in servers_map.items():
            parsed = _parse_server_entry(server_name, raw_entry, scope=scope, source_file=path_str)
            if parsed is not None:
                merged[parsed.name] = parsed

    return merged, loaded_files


class MCPRegistryService:
    """Manages additive MCP config loading, Pykka-actor tool discovery, and tool execution."""

    def __init__(
        self,
        *,
        settings: Optional[Settings] = None,
        discover_fn: Optional[DiscoverServerFn] = None,
        call_fn: Optional[CallToolFn] = None,
    ) -> None:
        self._settings = settings
        self._discover_fn = discover_fn
        self._call_fn = call_fn
        self._configs: Dict[str, MCPServerConfig] = {}
        self._statuses: Dict[str, MCPServerStatus] = {}
        self._loaded_files: List[str] = []

    @property
    def settings(self) -> Settings:
        return self._settings or get_settings()

    def reload_configs(self) -> Dict[str, MCPServerConfig]:
        """Reload additive MCP configurations from home and local paths."""
        cfg = self.settings
        configs, loaded_files = load_additive_mcp_configs(
            home_dir=cfg.MCP_HOME_DIR,
            local_dir=cfg.MCP_LOCAL_DIR,
            local_config_path=cfg.MCP_CONFIG_PATH,
        )
        self._configs = configs
        self._loaded_files = loaded_files

        # Preserve status entries for servers still configured; initialize unknown entries for new ones
        next_statuses: Dict[str, MCPServerStatus] = {}
        for name, server_cfg in configs.items():
            existing = self._statuses.get(name)
            if (
                existing is not None
                and existing.endpoint == server_cfg.endpoint_label
                and existing.enabled == server_cfg.enabled
            ):
                next_statuses[name] = existing.model_copy(
                    update={
                        "source_scope": server_cfg.source_scope,
                        "source_file": server_cfg.source_file,
                        "description": server_cfg.description,
                    }
                )
            else:
                next_statuses[name] = MCPServerStatus(
                    name=server_cfg.name,
                    transport=server_cfg.transport,
                    description=server_cfg.description,
                    enabled=server_cfg.enabled,
                    status="DISABLED" if not server_cfg.enabled else "UNKNOWN",
                    source_scope=server_cfg.source_scope,
                    source_file=server_cfg.source_file,
                    endpoint=server_cfg.endpoint_label,
                )
        self._statuses = next_statuses
        return dict(self._configs)

    async def _discover_single(
        self,
        server: MCPServerConfig,
        *,
        user_jwt: Optional[str] = None,
    ) -> MCPServerStatus:
        timeout = float(self.settings.MCP_REQUEST_TIMEOUT_SEC)
        if self._discover_fn is not None:
            res = self._discover_fn(server, timeout, user_jwt)
            return await res if inspect.isawaitable(res) else res

        actor = get_mcp_actor()
        return await asyncio.to_thread(
            actor.ask,
            {
                "type": "DISCOVER",
                "server": server,
                "timeout": timeout,
                "user_jwt": user_jwt,
            },
            timeout=timeout + 5.0,
        )

    async def refresh_all(self, *, user_jwt: Optional[str] = None) -> MCPRegistrySnapshot:
        """Reload configs and concurrently discover tools from every configured MCP server."""
        self.reload_configs()
        if self._configs:
            tasks = [self._discover_single(cfg, user_jwt=user_jwt) for cfg in self._configs.values()]
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for server_name, res in zip(self._configs.keys(), results):
                if isinstance(res, MCPServerStatus):
                    self._statuses[server_name] = res
                else:
                    cfg = self._configs[server_name]
                    self._statuses[server_name] = MCPServerStatus(
                        name=cfg.name,
                        transport=cfg.transport,
                        description=cfg.description,
                        enabled=cfg.enabled,
                        status="UNREACHABLE",
                        source_scope=cfg.source_scope,
                        source_file=cfg.source_file,
                        endpoint=cfg.endpoint_label,
                        error=str(res),
                    )
        return self.get_snapshot()

    def get_snapshot(self) -> MCPRegistrySnapshot:
        """Return the current registry configuration and live server/tool statuses."""
        if not self._configs and not self._loaded_files:
            self.reload_configs()
        servers = sorted(self._statuses.values(), key=lambda s: s.name)
        total_tools = sum(s.tool_count for s in servers if s.status == "CONNECTED")
        cfg = self.settings
        return MCPRegistrySnapshot(
            home_dir=str(Path(cfg.MCP_HOME_DIR).expanduser()),
            local_dir=str(Path(cfg.MCP_LOCAL_DIR).expanduser()),
            local_config_path=str(Path(cfg.MCP_CONFIG_PATH).expanduser()),
            loaded_files=list(self._loaded_files),
            servers=servers,
            total_tools=total_tools,
        )

    def get_available_tools(
        self,
        *,
        enabled_servers: Optional[Sequence[str]] = None,
    ) -> List[MCPToolDescriptor]:
        """Return all discovered tools across connected servers (optionally filtered by server allowlist)."""
        allow = {s.strip() for s in enabled_servers if s and s.strip()} if enabled_servers is not None else None
        tools: List[MCPToolDescriptor] = []
        for name, status_obj in sorted(self._statuses.items()):
            if not status_obj.enabled or status_obj.status != "CONNECTED":
                continue
            if allow is not None and name not in allow:
                continue
            tools.extend(status_obj.tools)
        return tools

    async def call_tool(
        self,
        *,
        server_name: str,
        tool_name: str,
        arguments: Dict[str, Any],
        user_jwt: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Execute a tool on a configured downstream MCP server via MCPClientActor."""
        server = self._configs.get(server_name)
        if server is None:
            return {
                "ok": False,
                "payload": None,
                "duration_ms": 0.0,
                "error": f"MCP server '{server_name}' is not configured.",
            }
        if not server.enabled:
            return {
                "ok": False,
                "payload": None,
                "duration_ms": 0.0,
                "error": f"MCP server '{server_name}' is disabled.",
            }

        timeout = float(self.settings.MCP_REQUEST_TIMEOUT_SEC)
        if self._call_fn is not None:
            res = self._call_fn(server, tool_name, arguments, timeout, user_jwt)
            return await res if inspect.isawaitable(res) else res

        actor = get_mcp_actor()
        return await asyncio.to_thread(
            actor.ask,
            {
                "type": "CALL_TOOL",
                "server": server,
                "tool_name": tool_name,
                "arguments": arguments,
                "timeout": timeout,
                "user_jwt": user_jwt,
            },
            timeout=timeout + 5.0,
        )


mcp_registry_service = MCPRegistryService()
