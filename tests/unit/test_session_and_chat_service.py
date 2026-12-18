"""Unit tests for per-user auditable soft-delete session history and Genkit+MCP chat orchestration."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict

from gosmart_graphite_agent.core.config import Settings
from gosmart_graphite_agent.model.chat import ChatTurnRequest
from gosmart_graphite_agent.model.mcp_registry import MCPServerConfig, MCPServerStatus, MCPToolDescriptor
from gosmart_graphite_agent.service.chat_service import (
    AgentChatService,
    detect_mcp_friction,
    extract_display_blocks,
)
from gosmart_graphite_agent.service.mcp_registry_service import MCPRegistryService
from gosmart_graphite_agent.service.session_service import SessionService


def test_per_user_session_isolation_and_auditable_soft_delete() -> None:
    svc = SessionService(use_memory_fallback=True)

    s_alice_1 = asyncio.run(svc.create_session(user_id="user-alice", title="Alice 1", acted_by="user:alice"))
    s_alice_2 = asyncio.run(svc.create_session(user_id="user-alice", title="Alice 2", acted_by="user:alice"))
    s_bob_1 = asyncio.run(svc.create_session(user_id="user-bob", title="Bob 1", acted_by="user:bob"))

    asyncio.run(
        svc.append_message(
            user_id="user-alice",
            session_id=s_alice_1.id,
            role="user",
            content="Check Graphite PACS",
            acted_by="user:alice",
        )
    )

    # Bob cannot see or delete Alice's sessions
    assert asyncio.run(svc.get_session(user_id="user-bob", session_id=s_alice_1.id)) is None
    bob_del_alice = asyncio.run(
        svc.soft_delete_session(user_id="user-bob", session_id=s_alice_1.id, acted_by="user:bob")
    )
    assert bob_del_alice.cleared_sessions == 0
    assert len(asyncio.run(svc.list_sessions(user_id="user-alice"))) == 2

    # Alice soft-deletes one session -> hidden from active list, preserved as Action='DELETE' for audit
    res_one = asyncio.run(svc.soft_delete_session(user_id="user-alice", session_id=s_alice_1.id, acted_by="user:alice"))
    assert res_one.cleared_sessions == 1
    assert res_one.cleared_messages == 1
    assert res_one.soft_deleted is True
    assert asyncio.run(svc.get_session(user_id="user-alice", session_id=s_alice_1.id)) is None
    assert svc._mem_sessions[s_alice_1.id]["Action"] == "DELETE"
    assert svc._mem_messages[s_alice_1.id][0]["Action"] == "DELETE"

    # Alice clears all remaining sessions -> Bob's session remains untouched
    res_all = asyncio.run(svc.clear_user_sessions(user_id="user-alice", acted_by="user:alice"))
    assert res_all.cleared_sessions == 1
    assert res_all.soft_deleted is True
    assert asyncio.run(svc.list_sessions(user_id="user-alice")) == []
    assert svc._mem_sessions[s_alice_2.id]["Action"] == "DELETE"

    bob_sessions = asyncio.run(svc.list_sessions(user_id="user-bob"))
    assert len(bob_sessions) == 1
    assert bob_sessions[0].id == s_bob_1.id


def test_agent_chat_service_executes_mcp_tool_and_builds_graph_and_table_blocks(tmp_path: Path) -> None:
    mcp_file = tmp_path / "mcp_servers.json"
    mcp_file.write_text(
        json.dumps({"mcpServers": {"gosmart-graphite": {"url": "http://127.0.0.1:8086/mcp"}}}),
        encoding="utf-8",
    )
    cfg = Settings(
        _env_file=None,
        INFERENCE_PROVIDER="googleai",
        INFERENCE_MODEL="gemini-3.1-flash-lite",
        MCP_HOME_DIR=str(tmp_path / "no_home"),
        MCP_LOCAL_DIR=str(tmp_path / "no_local"),
        MCP_CONFIG_PATH=str(mcp_file),
    )

    def _discover(server: MCPServerConfig, _timeout: float, _jwt: str | None) -> MCPServerStatus:
        return MCPServerStatus(
            name=server.name,
            transport=server.transport,
            enabled=True,
            status="CONNECTED",
            endpoint=server.endpoint_label,
            tool_count=2,
            tools=[
                MCPToolDescriptor(
                    qualified_name="gosmart-graphite__graph_topology",
                    server_name="gosmart-graphite",
                    tool_name="graph_topology",
                    description="Return graph nodes and edges",
                ),
                MCPToolDescriptor(
                    qualified_name="gosmart-graphite__list_ae_titles",
                    server_name="gosmart-graphite",
                    tool_name="list_ae_titles",
                    description="List DICOM AE titles",
                ),
            ],
        )

    def _call(
        _server: MCPServerConfig,
        tool_name: str,
        _args: Dict[str, Any],
        _timeout: float,
        _jwt: str | None,
    ) -> Dict[str, Any]:
        if tool_name == "graph_topology":
            return {
                "ok": True,
                "duration_ms": 14.5,
                "payload": {
                    "nodes": [
                        {"id": "p1", "label": "Patient 001", "type": "Patient"},
                        {"id": "s1", "label": "Head CT", "type": "Study"},
                    ],
                    "edges": [{"id": "e1", "source": "p1", "target": "s1", "label": "HAS_STUDY"}],
                },
            }
        return {
            "ok": True,
            "duration_ms": 8.2,
            "payload": {
                "items": [
                    {"ae_title": "GOSMART_GRAPHITE", "port": 11112, "status": "ACTIVE"},
                    {"ae_title": "MOCK_SCU", "port": 11113, "status": "ACTIVE"},
                ]
            },
        }

    registry = MCPRegistryService(settings=cfg, discover_fn=_discover, call_fn=_call)
    asyncio.run(registry.refresh_all())
    sessions = SessionService(settings=cfg, use_memory_fallback=True)

    async def _fake_generate(_system: str, _prompt: str, tools, exec_tool) -> str:
        assert len(tools) == 2
        await exec_tool("gosmart-graphite", "graph_topology", {"limit": 5})
        await exec_tool("gosmart-graphite", "list_ae_titles", {})
        return "Retrieved live graph topology and 2 active DICOM AE titles from gosmart-graphite."

    chat_svc = AgentChatService(
        settings=cfg,
        mcp_registry=registry,
        sessions=sessions,
        generate_fn=_fake_generate,
    )

    resp = asyncio.run(
        chat_svc.chat(
            ChatTurnRequest(message="Show PACS topology and AE titles", mode="auto"),
            user={"id": "u-admin", "primary_email": "admin@gosmart.health", "display_name": "Admin"},
        )
    )

    assert resp.provider == "googleai"
    assert resp.model == "gemini-3.1-flash-lite"
    assert resp.mode == "split"
    assert len(resp.tool_calls) == 2
    assert [b.block_type for b in resp.blocks] == ["graph", "table"]
    assert len(resp.blocks[0].nodes) == 2
    assert resp.blocks[1].columns == ["ae_title", "port", "status"]

    # History was persisted to the user's session
    stored = asyncio.run(sessions.get_session(user_id="u-admin", session_id=resp.session_id))
    assert stored is not None
    assert len(stored.messages) == 2
    assert stored.messages[0].role == "user"
    assert stored.messages[1].role == "assistant"
    assert len(stored.messages[1].blocks) == 2


def test_extract_display_blocks_handles_kv_status_dict() -> None:
    from gosmart_graphite_agent.model.mcp_registry import MCPToolCallTrace

    trace = MCPToolCallTrace(
        server_name="gosmart-graphite",
        tool_name="health_check",
        qualified_name="gosmart-graphite__health_check",
        status="ok",
    )
    blocks = extract_display_blocks([(trace, {"overall_status": "HEALTHY", "storage": "file:///tmp"})])
    assert len(blocks) == 1
    assert blocks[0].block_type == "table"
    assert blocks[0].columns == ["Property", "Value"]
    assert len(blocks[0].rows) == 2


def test_system_prompt_mcp_first_default_and_env_overrides() -> None:
    default_svc = AgentChatService(settings=Settings(_env_file=None))
    default_prompt = default_svc.resolve_system_prompt()
    assert "System Administrator assistant for gosmart.health" in default_prompt
    assert "instead of answering from general LLM knowledge" in default_prompt

    extra_svc = AgentChatService(settings=Settings(_env_file=None, SYSTEM_PROMPT_EXTRA="Always cite DICOM tags."))
    assert extra_svc.resolve_system_prompt().endswith("Always cite DICOM tags.")

    override_svc = AgentChatService(settings=Settings(_env_file=None, SYSTEM_PROMPT="Custom strict prompt"))
    assert override_svc.resolve_system_prompt() == "Custom strict prompt"


def test_detect_mcp_friction_signals() -> None:
    from gosmart_graphite_agent.model.mcp_registry import MCPToolCallTrace

    tool = MCPToolDescriptor(
        qualified_name="gosmart-graphite__health_check",
        server_name="gosmart-graphite",
        tool_name="health_check",
    )
    unreachable_srv = MCPServerStatus(
        name="dicom-py-mock-server",
        transport="sse",
        enabled=True,
        status="UNREACHABLE",
        endpoint="http://127.0.0.1:8000/sse",
    )

    # 1. Zero-tool fallback + unreachable server
    signals_fallback = detect_mcp_friction(
        message="Check current PACS DICOM storage utilization",
        available_tools=[tool],
        tool_traces=[],
        server_statuses=[unreachable_srv],
        max_tool_rounds=6,
    )
    types_1 = {s.signal_type for s in signals_fallback}
    assert "zero_tool_fallback" in types_1
    assert "server_unreachable" in types_1

    # Casual greeting should NOT trigger zero_tool_fallback
    signals_hi = detect_mcp_friction(
        message="hello!",
        available_tools=[tool],
        tool_traces=[],
        server_statuses=[],
        max_tool_rounds=6,
    )
    assert signals_hi == []

    # 2. Tool error + repeated retry + max_rounds_reached
    err_trace = MCPToolCallTrace(
        server_name="gosmart-graphite",
        tool_name="health_check",
        qualified_name="gosmart-graphite__health_check",
        arguments={"detail": True},
        status="error",
        duration_ms=12.0,
        error="ValidationError",
    )
    signals_err = detect_mcp_friction(
        message="Check health",
        available_tools=[tool],
        tool_traces=[err_trace, err_trace],
        server_statuses=[],
        max_tool_rounds=2,
    )
    types_2 = {s.signal_type for s in signals_err}
    assert {"tool_error", "repeated_tool_retry", "max_rounds_reached"} <= types_2


def test_record_feedback_enforces_per_user_isolation() -> None:
    svc = SessionService(use_memory_fallback=True)
    sess = asyncio.run(svc.create_session(user_id="user-alice", title="Test", acted_by="user:alice"))
    msg = asyncio.run(
        svc.append_message(
            user_id="user-alice",
            session_id=sess.id,
            role="assistant",
            content="No tool called",
            acted_by="agent",
        )
    )

    # Bob cannot submit feedback on Alice's message
    assert (
        asyncio.run(
            svc.record_feedback(
                user_id="user-bob",
                message_id=msg.id,
                rating="down",
                category="ignored_mcp",
                acted_by="user:bob",
            )
        )
        is None
    )

    # Alice can submit feedback and it is stored as an auditable record
    saved = asyncio.run(
        svc.record_feedback(
            user_id="user-alice",
            message_id=msg.id,
            rating="down",
            category="missing_mcp_tool",
            note="Need AE title validation tool",
            acted_by="user:alice",
        )
    )
    assert saved is not None
    assert saved.category == "missing_mcp_tool"
    assert saved.rating == "down"
