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


def test_extract_display_blocks_handles_mcp_markdown_table_payload() -> None:
    from gosmart_graphite_agent.model.mcp_registry import MCPToolCallTrace

    patient_md = """| Patient ID | Patient Name |
| :--- | :--- |
| S99916806 | Hettinger594^Alden634^Frankie174^Mr.^JD |
| S99948994 | Ebert178^Allen322^Norris589^Mr. |
| S99930985 | Connelly992^Betsy439^Suellen60^Mrs. |
| S99940699 | Paucek755^Bobbie849^Zane918^Mr. |
| S99967353 | Altenwerth646^Brady998^Filiberto722^Mr. |
| S99993647 | Rippin620^Bruno518^Virgil85^Mr. |
| S99993452 | Murray856^Carroll471^^Mr. |
| S99992538 | Roberts511^Damion480^Dorsey40^Mr. |
| S99917662 | Boehm581^Danna372^Arlena205^Ms. |
| S99956531 | Zulauf375^Darcy899^Rory188^Mrs. |"""

    trace = MCPToolCallTrace(
        server_name="gosmart-graphite",
        tool_name="list_patients",
        qualified_name="gosmart-graphite__list_patients",
        status="ok",
    )
    blocks = extract_display_blocks([(trace, patient_md)])
    assert len(blocks) == 1
    assert blocks[0].block_type == "table"
    assert blocks[0].title == "gosmart-graphite · list_patients"
    assert blocks[0].columns == ["Patient ID", "Patient Name"]
    assert len(blocks[0].rows) == 10
    assert blocks[0].rows[0] == {
        "Patient ID": "S99916806",
        "Patient Name": "Hettinger594^Alden634^Frankie174^Mr.^JD",
    }
    assert blocks[0].rows[-1]["Patient ID"] == "S99956531"


def test_extract_display_blocks_reply_text_markdown_table_and_fences() -> None:
    reply = """Here are the available tools:

### gosmart-graphite Tools
| Tool | Description |
| --- | --- |
| list_patients | List recent patients |
| health_check | Check server health |

Example ignored table inside a fenced code block:
```markdown
| Ignored | Col |
| --- | --- |
| a | b |
```
"""
    blocks = extract_display_blocks([], reply_text=reply)
    assert len(blocks) == 1
    assert blocks[0].block_type == "table"
    assert blocks[0].title == "gosmart-graphite Tools"
    assert blocks[0].columns == ["Tool", "Description"]
    assert len(blocks[0].rows) == 2


def test_extract_display_blocks_multiple_tables_and_no_reply_duplication() -> None:
    from gosmart_graphite_agent.model.mcp_registry import MCPToolCallTrace

    multi_md = """**Table One**
| A | B |
| --- | --- |
| 1 | 2 |

**Table Two**
| C | D |
| :--- | ---: |
| 3 | 4 |
"""
    trace = MCPToolCallTrace(
        server_name="gosmart-graphite",
        tool_name="summary",
        qualified_name="gosmart-graphite__summary",
        status="ok",
    )
    blocks = extract_display_blocks([(trace, multi_md)])
    assert len(blocks) == 2
    assert blocks[0].title == "gosmart-graphite · summary — Table One"
    assert blocks[1].title == "gosmart-graphite · summary — Table Two"

    # When tool_results already produced a table block, reply_text Markdown table is not duplicated
    reply_dup = """| X | Y |
| --- | --- |
| 9 | 10 |"""
    blocks_no_dup = extract_display_blocks([(trace, {"items": [{"col": "val"}]})], reply_text=reply_dup)
    assert len(blocks_no_dup) == 1
    assert blocks_no_dup[0].columns == ["col"]


def test_agent_chat_service_auto_displays_markdown_table_from_mcp_tool(tmp_path: Path) -> None:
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
            tool_count=1,
            tools=[
                MCPToolDescriptor(
                    qualified_name="gosmart-graphite__list_patients",
                    server_name="gosmart-graphite",
                    tool_name="list_patients",
                    description="List recent patients",
                ),
            ],
        )

    patient_md = """| Patient ID | Patient Name |
| :--- | :--- |
| S99916806 | Hettinger594^Alden634^Frankie174^Mr.^JD |
| S99948994 | Ebert178^Allen322^Norris589^Mr. |"""

    def _call(
        _server: MCPServerConfig,
        _tool_name: str,
        _args: Dict[str, Any],
        _timeout: float,
        _jwt: str | None,
    ) -> Dict[str, Any]:
        return {"ok": True, "duration_ms": 5.0, "payload": patient_md}

    registry = MCPRegistryService(settings=cfg, discover_fn=_discover, call_fn=_call)
    asyncio.run(registry.refresh_all())
    sessions = SessionService(settings=cfg, use_memory_fallback=True)

    async def _fake_generate(_system: str, _prompt: str, _tools, exec_tool) -> str:
        res = await exec_tool("gosmart-graphite", "list_patients", {"limit": 2})
        return f"Found 2 recent patients:\n\n{res}"

    chat_svc = AgentChatService(
        settings=cfg,
        mcp_registry=registry,
        sessions=sessions,
        generate_fn=_fake_generate,
    )
    resp = asyncio.run(
        chat_svc.chat(
            ChatTurnRequest(message="list 10 recent patients", mode="auto"),
            user={"id": "u-admin", "primary_email": "admin@gosmart.health", "display_name": "Admin"},
        )
    )
    assert resp.mode == "split"
    assert len(resp.blocks) == 1
    assert resp.blocks[0].block_type == "table"
    assert resp.blocks[0].columns == ["Patient ID", "Patient Name"]
    assert len(resp.blocks[0].rows) == 2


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


def test_markdown_detection_preview_preservation_and_text_blocks() -> None:
    from gosmart_graphite_agent.model.mcp_registry import MCPToolCallTrace
    from gosmart_graphite_agent.service.chat_service import (
        _preview_payload,
        looks_like_markdown,
        resolve_display_mode,
    )
    from gosmart_graphite_agent.service.session_service import _safe_parse_tool_calls

    # Detection positives
    assert looks_like_markdown("# Diagnostics\nAll services healthy.")
    assert looks_like_markdown("- Graphite: ok\n- Dictionary: ok")
    assert looks_like_markdown('```json\n{"ok": true}\n```')
    assert looks_like_markdown("See [GoSmart Docs](https://gosmart.health/docs)")

    # Detection negatives (plain strings & JSON payloads)
    assert not looks_like_markdown("")
    assert not looks_like_markdown("HEALTHY")
    assert not looks_like_markdown('{"overall_status": "HEALTHY", "items": [1, 2]}')

    # Preview preserves Markdown newlines and handles long strings cleanly
    md_report = "# Status\r\n\r\n- Item A: ok\r\n- Item B: ok"
    preview = _preview_payload(md_report)
    assert "\n" in preview
    assert "\r" not in preview
    assert preview.startswith("# Status\n\n- Item A: ok")

    long_md = ("- line entry\n" * 300).strip()
    truncated = _preview_payload(long_md)
    assert len(truncated) == 2000
    assert truncated.endswith("…")
    assert "\n" in truncated

    # Non-table Markdown string MCP output -> DisplayBlock(block_type="text"), auto mode stays "text" (chip)
    trace = MCPToolCallTrace(
        server_name="gosmart-graphite",
        tool_name="diagnostics",
        qualified_name="gosmart-graphite__diagnostics",
        status="ok",
    )
    blocks = extract_display_blocks([(trace, md_report)])
    assert len(blocks) == 1
    assert blocks[0].block_type == "text"
    assert blocks[0].title == "gosmart-graphite · diagnostics"
    assert blocks[0].text == "# Status\n\n- Item A: ok\n- Item B: ok"
    assert resolve_display_mode("auto", blocks) == "text"

    # JSON-wrapped Markdown payload -> DisplayBlock(block_type="text") instead of 2-column KV table
    wrapped_blocks = extract_display_blocks(
        [(trace, {"title": "Daily Summary", "markdown": "## Summary\n\n- All checks passed"})]
    )
    assert len(wrapped_blocks) == 1
    assert wrapped_blocks[0].block_type == "text"
    assert wrapped_blocks[0].title == "gosmart-graphite · diagnostics — Daily Summary"
    assert wrapped_blocks[0].text == "## Summary\n\n- All checks passed"

    # Backward compatibility: legacy tool_calls_json without result_format deserializes cleanly
    legacy_json = json.dumps(
        [
            {
                "server_name": "gosmart-graphite",
                "tool_name": "health_check",
                "qualified_name": "gosmart-graphite__health_check",
                "status": "ok",
                "result_preview": "ok",
            }
        ]
    )
    parsed_traces = _safe_parse_tool_calls(legacy_json)
    assert len(parsed_traces) == 1
    assert parsed_traces[0].result_format is None


def test_agent_chat_service_propagates_markdown_result_format(tmp_path: Path) -> None:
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
            tool_count=1,
            tools=[
                MCPToolDescriptor(
                    qualified_name="gosmart-graphite__report",
                    server_name="gosmart-graphite",
                    tool_name="report",
                    description="Return Markdown report",
                )
            ],
        )

    md_doc = "# System Report\n\n- PACS: **Healthy**\n- Storage: `82% free`"

    def _call(
        _server: MCPServerConfig,
        _tool_name: str,
        _args: Dict[str, Any],
        _timeout: float,
        _jwt: str | None,
    ) -> Dict[str, Any]:
        return {"ok": True, "duration_ms": 4.2, "payload": {"markdown": md_doc}, "result_format": "json"}

    registry = MCPRegistryService(settings=cfg, discover_fn=_discover, call_fn=_call)
    asyncio.run(registry.refresh_all())
    sessions = SessionService(settings=cfg, use_memory_fallback=True)

    async def _fake_generate(_system: str, _prompt: str, _tools, exec_tool) -> str:
        await exec_tool("gosmart-graphite", "report", {})
        return md_doc

    chat_svc = AgentChatService(
        settings=cfg,
        mcp_registry=registry,
        sessions=sessions,
        generate_fn=_fake_generate,
    )
    resp = asyncio.run(
        chat_svc.chat(
            ChatTurnRequest(message="generate system report", mode="auto"),
            user={"id": "u-admin", "primary_email": "admin@gosmart.health", "display_name": "Admin"},
        )
    )
    # Non-table Markdown stays a clickable TEXT chip in auto mode (does not auto-split)
    assert resp.mode == "text"
    assert len(resp.blocks) == 1
    assert resp.blocks[0].block_type == "text"
    assert resp.blocks[0].text == md_doc
    assert len(resp.tool_calls) == 1
    assert resp.tool_calls[0].result_format == "markdown"
    assert resp.tool_calls[0].result_preview == md_doc


def test_extract_display_blocks_unwraps_result_and_series_instances() -> None:
    from gosmart_graphite_agent.model.mcp_registry import MCPToolCallTrace

    def _trace(tool_name: str) -> MCPToolCallTrace:
        return MCPToolCallTrace(
            server_name="gosmart-graphite",
            tool_name=tool_name,
            qualified_name=f"gosmart-graphite__{tool_name}",
            status="ok",
        )

    # 1. MCP SDK {"result": [...]} envelope for list_patients
    patients = [
        {
            "patient_id": "PT-1",
            "patient_name": "DOE^JANE",
            "patient_birth_date": "19800101",
            "patient_sex": "F",
            "groups": ["GoSmart Health"],
            "study_count": 2,
        }
    ]
    p_blocks = extract_display_blocks([(_trace("list_patients"), {"result": patients})])
    assert len(p_blocks) == 1
    assert p_blocks[0].block_type == "table"
    assert p_blocks[0].title == "gosmart-graphite · list_patients"
    assert p_blocks[0].columns == [
        "patient_id",
        "patient_name",
        "patient_birth_date",
        "patient_sex",
        "groups",
        "study_count",
    ]
    assert p_blocks[0].rows[0]["groups"] == '["GoSmart Health"]'

    # 2. MCP SDK {"result": {"series": [...], "count": 1}} envelope
    s_blocks = extract_display_blocks(
        [
            (
                _trace("list_series"),
                {"result": {"series": [{"series_instance_uid": "2.25.2", "modality": "MR"}], "count": 1}},
            )
        ]
    )
    assert len(s_blocks) == 1
    assert s_blocks[0].block_type == "table"
    assert s_blocks[0].columns == ["series_instance_uid", "modality"]

    # 3. MCP SDK {"result": {"instances": [...], "count": 1}} envelope
    i_blocks = extract_display_blocks(
        [(_trace("list_instances"), {"result": {"instances": [{"sop_instance_uid": "2.25.3"}], "count": 1}})]
    )
    assert len(i_blocks) == 1
    assert i_blocks[0].block_type == "table"
    assert i_blocks[0].columns == ["sop_instance_uid"]


def test_extract_tool_result_payload_multi_text_json_dicts() -> None:
    from types import SimpleNamespace

    from gosmart_graphite_agent.actor.mcp_actor import _extract_tool_result_payload

    call_result = SimpleNamespace(
        isError=False,
        structuredContent=None,
        content=[
            SimpleNamespace(text='{"patient_id": "PT-1", "patient_sex": "F"}'),
            SimpleNamespace(text='{"patient_id": "PT-2", "patient_sex": "M"}'),
        ],
    )
    payload, is_error = _extract_tool_result_payload(call_result)
    assert not is_error
    assert payload == [
        {"patient_id": "PT-1", "patient_sex": "F"},
        {"patient_id": "PT-2", "patient_sex": "M"},
    ]

    plain_result = SimpleNamespace(
        isError=False,
        structuredContent=None,
        content=[SimpleNamespace(text="line one"), SimpleNamespace(text="line two")],
    )
    plain_payload, _ = _extract_tool_result_payload(plain_result)
    assert plain_payload == "line one\nline two"


def test_build_prompt_lists_all_tools_without_truncation() -> None:
    tools = [
        MCPToolDescriptor(
            qualified_name=f"srv__tool_{i:02d}",
            server_name="srv",
            tool_name=f"tool_{i:02d}",
            description=f"Tool {i:02d}",
        )
        for i in range(55)
    ]
    prompt = AgentChatService._build_prompt("list conditions", [], tools)
    assert "srv__tool_00" in prompt
    assert "srv__tool_40" in prompt
    assert "srv__tool_54" in prompt


def test_extract_display_blocks_handles_fhir_entity_keys() -> None:
    from gosmart_graphite_agent.model.mcp_registry import MCPToolCallTrace

    def _trace(name: str) -> MCPToolCallTrace:
        return MCPToolCallTrace(
            server_name="gosmart-graphite",
            tool_name=name,
            qualified_name=f"gosmart-graphite__{name}",
            status="ok",
        )

    for key, tool_name, col in (
        ("imaging_studies", "list_imaging_studies", "study_uid"),
        ("diagnostic_reports", "list_imaging_study_diagnostic_reports", "resource_id"),
        ("observations", "list_imaging_study_observations", "resource_id"),
        ("conditions", "list_imaging_study_conditions", "resource_id"),
    ):
        blocks = extract_display_blocks([(_trace(tool_name), {"result": {key: [{col: "val-1"}], "count": 1}})])
        assert len(blocks) == 1
        assert blocks[0].block_type == "table"
        assert blocks[0].columns == [col]


def test_agent_chat_service_populates_warnings_on_mcp_tool_error(tmp_path: Path) -> None:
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
            tool_count=1,
            tools=[
                MCPToolDescriptor(
                    qualified_name="gosmart-graphite__list_imaging_study_conditions",
                    server_name="gosmart-graphite",
                    tool_name="list_imaging_study_conditions",
                    description="List conditions for an ImagingStudy",
                )
            ],
        )

    def _call(
        _server: MCPServerConfig,
        _tool_name: str,
        _args: Dict[str, Any],
        _timeout: float,
        _jwt: str | None,
    ) -> Dict[str, Any]:
        return {"ok": False, "duration_ms": 5.0, "payload": None, "error": "ImagingStudy not found"}

    registry = MCPRegistryService(settings=cfg, discover_fn=_discover, call_fn=_call)
    asyncio.run(registry.refresh_all())
    sessions = SessionService(settings=cfg, use_memory_fallback=True)

    async def _fake_generate(_system: str, _prompt: str, _tools, exec_tool) -> str:
        await exec_tool("gosmart-graphite", "list_imaging_study_conditions", {"accession_number": "MISSING"})
        return "No matching ImagingStudy was found."

    chat_svc = AgentChatService(
        settings=cfg,
        mcp_registry=registry,
        sessions=sessions,
        generate_fn=_fake_generate,
    )
    resp = asyncio.run(
        chat_svc.chat(
            ChatTurnRequest(message="list conditions for MISSING", mode="auto"),
            user={"id": "u-admin", "primary_email": "admin@gosmart.health", "display_name": "Admin"},
        )
    )
    assert len(resp.warnings) == 1
    assert "list_imaging_study_conditions" in resp.warnings[0]
    assert "ImagingStudy not found" in resp.warnings[0]
