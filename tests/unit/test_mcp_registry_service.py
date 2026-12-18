"""Unit tests for additive MCP config loading (~/.gosmart-health/mcp + local precedence) and actor."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from gosmart_graphite_agent.actor.mcp_actor import MCPClientActor
from gosmart_graphite_agent.core.config import Settings
from gosmart_graphite_agent.model.mcp_registry import MCPServerConfig, MCPServerStatus, MCPToolDescriptor
from gosmart_graphite_agent.service.mcp_registry_service import MCPRegistryService, load_additive_mcp_configs


def test_additive_mcp_config_merge_local_takes_precedence(tmp_path: Path) -> None:
    home_dir = tmp_path / "home_mcp"
    local_dir = tmp_path / "local_mcp_dir"
    local_file = tmp_path / "mcp_servers.json"
    home_dir.mkdir()
    local_dir.mkdir()

    # Home file 1: defines graphite + dictionary
    (home_dir / "01_base.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "gosmart-graphite": {
                        "transport": "streamable-http",
                        "url": "http://home-graphite:8086/mcp",
                        "description": "Home Graphite",
                    },
                    "gosmart-dictionary": {
                        "httpUrl": "http://home-ds:8081/mcp",
                        "description": "Home Dictionary",
                    },
                }
            }
        ),
        encoding="utf-8",
    )

    # Local dir file: adds mock server (SSE inferred from serverUrl)
    (local_dir / "mock.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "dicom-py-mock-server": {
                        "serverUrl": "http://127.0.0.1:8000/sse",
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    # Local root file: overrides graphite URL & adds stdio de-id server
    local_file.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "gosmart-graphite": {
                        "transport": "streamable-http",
                        "url": "http://127.0.0.1:8086/mcp",
                        "forward_user_jwt": True,
                        "description": "Local Graphite Override",
                    },
                    "dicom-transformer": {
                        "command": "dicom-rs-transformer",
                        "args": ["--mcp"],
                    },
                }
            }
        ),
        encoding="utf-8",
    )

    configs, loaded_files = load_additive_mcp_configs(
        home_dir=home_dir,
        local_dir=local_dir,
        local_config_path=local_file,
    )

    assert len(loaded_files) == 3
    assert set(configs.keys()) == {
        "gosmart-graphite",
        "gosmart-dictionary",
        "dicom-py-mock-server",
        "dicom-transformer",
    }

    # Local took precedence over home for gosmart-graphite
    assert configs["gosmart-graphite"].url == "http://127.0.0.1:8086/mcp"
    assert configs["gosmart-graphite"].source_scope == "local"
    assert configs["gosmart-graphite"].forward_user_jwt is True

    # Non-overlapping home server was preserved additively
    assert configs["gosmart-dictionary"].url == "http://home-ds:8081/mcp"
    assert configs["gosmart-dictionary"].source_scope == "home"

    # Transport inference checks
    assert configs["dicom-py-mock-server"].transport == "sse"
    assert configs["dicom-transformer"].transport == "stdio"


def test_mcp_registry_refresh_and_tool_filtering(tmp_path: Path) -> None:
    local_file = tmp_path / "mcp_servers.json"
    local_file.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "graphite": {"url": "http://127.0.0.1:8086/mcp"},
                    "mock": {"url": "http://127.0.0.1:8000/sse"},
                    "disabled_srv": {"url": "http://127.0.0.1:9999/mcp", "enabled": False},
                }
            }
        ),
        encoding="utf-8",
    )

    def _fake_discover(server: MCPServerConfig, _timeout: float, _jwt: str | None) -> MCPServerStatus:
        if not server.enabled:
            return MCPServerStatus(
                name=server.name,
                transport=server.transport,
                enabled=False,
                status="DISABLED",
                endpoint=server.endpoint_label,
            )
        return MCPServerStatus(
            name=server.name,
            transport=server.transport,
            enabled=True,
            status="CONNECTED",
            endpoint=server.endpoint_label,
            tool_count=1,
            tools=[
                MCPToolDescriptor(
                    qualified_name=f"{server.name}__health",
                    server_name=server.name,
                    tool_name="health",
                    description="Check health",
                )
            ],
        )

    cfg = Settings(
        _env_file=None,
        MCP_HOME_DIR=str(tmp_path / "nonexistent_home"),
        MCP_LOCAL_DIR=str(tmp_path / "nonexistent_local_dir"),
        MCP_CONFIG_PATH=str(local_file),
    )
    registry = MCPRegistryService(settings=cfg, discover_fn=_fake_discover)
    snapshot = asyncio.run(registry.refresh_all())

    assert snapshot.total_tools == 2
    assert len(snapshot.servers) == 3

    all_tools = registry.get_available_tools()
    assert {t.qualified_name for t in all_tools} == {"graphite__health", "mock__health"}

    scoped_tools = registry.get_available_tools(enabled_servers=["graphite"])
    assert [t.qualified_name for t in scoped_tools] == ["graphite__health"]


def test_mcp_client_actor_ping_and_shutdown() -> None:
    actor = MCPClientActor.start()
    try:
        resp = actor.ask({"type": "PING"}, timeout=5.0)
        assert resp == {"status": "alive"}
    finally:
        actor.stop()


def test_loads_parent_gosmart_health_mcp_servers_json_and_infers_sse_with_query(tmp_path: Path) -> None:
    local_root = tmp_path / ".gosmart-health"
    local_root.mkdir()
    (local_root / "mcp_servers.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "gosmart-graphite": {
                        "url": "http://localhost:8086/sse?api_key=gs_live_example",
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    configs, loaded_files = load_additive_mcp_configs(
        home_dir=tmp_path / "missing_home" / "mcp",
        local_dir=local_root / "mcp",
        local_config_path=tmp_path / "missing.json",
    )
    assert len(loaded_files) == 1
    assert "gosmart-graphite" in configs
    assert configs["gosmart-graphite"].transport == "sse"
    assert configs["gosmart-graphite"].source_scope == "local"
