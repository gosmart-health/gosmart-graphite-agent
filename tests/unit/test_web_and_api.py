"""Modular FastAPI endpoint and HTML portal tests for login, workspace, sessions, and MCP API."""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

import pytest
from fastapi.testclient import TestClient

from gosmart_graphite_agent.core.config import Settings, get_settings
from gosmart_graphite_agent.main import create_app
from gosmart_graphite_agent.model.chat import ChatTurnResponse
from gosmart_graphite_agent.service import chat_service as chat_mod
from gosmart_graphite_agent.service import mcp_registry_service as mcp_mod
from gosmart_graphite_agent.service import session_service as session_mod
from gosmart_graphite_agent.service import user_service as user_mod


def _extract_csrf(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert match is not None, "Expected csrf_token hidden input in HTML form"
    return match.group(1)


@pytest.fixture
def test_client(monkeypatch: pytest.MonkeyPatch, tmp_path):
    """Build a TestClient with isolated in-memory sessions and mocked Graphite user store."""
    cfg = Settings(
        _env_file=None,
        DEV_MODE=True,
        LOG_TO_FILE=False,
        MCP_HOME_DIR=str(tmp_path / "empty_home"),
        MCP_LOCAL_DIR=str(tmp_path / "empty_local"),
        MCP_CONFIG_PATH=str(tmp_path / "missing.json"),
    )
    monkeypatch.setattr("gosmart_graphite_agent.core.config.get_settings", lambda: cfg)
    monkeypatch.setattr("gosmart_graphite_agent.core.auth_dependency.get_settings", lambda: cfg)
    monkeypatch.setattr("gosmart_graphite_agent.core.security.get_settings", lambda: cfg)
    monkeypatch.setattr("gosmart_graphite_agent.web.router.get_settings", lambda: cfg)
    monkeypatch.setattr("gosmart_graphite_agent.api.v1.endpoints.auth.get_settings", lambda: cfg)
    monkeypatch.setattr("gosmart_graphite_agent.main.get_settings", lambda: cfg)

    fake_users: Dict[str, Dict[str, Any]] = {
        "u-admin": {
            "id": "u-admin",
            "primary_email": "admin@gosmart.health",
            "display_name": "System Administrator",
            "is_active": True,
            "system_roles": ["PLATFORM_ADMIN", "USER"],
            "groups": [],
        }
    }

    async def _auth_local(identifier: str, password: str) -> Optional[Dict[str, Any]]:
        if identifier.lower() in {"admin", "admin@gosmart.health"} and password == "GraphitePass123!":
            return dict(fake_users["u-admin"])
        return None

    async def _get_user_by_id(user_id: str, **_kwargs: Any) -> Optional[Dict[str, Any]]:
        u = fake_users.get(user_id)
        return dict(u) if u else None

    monkeypatch.setattr(user_mod.user_service, "authenticate_local", _auth_local)
    monkeypatch.setattr(user_mod.user_service, "get_user_by_id", _get_user_by_id)

    mem_sessions = session_mod.SessionService(settings=cfg, use_memory_fallback=True)
    monkeypatch.setattr(session_mod, "session_service", mem_sessions)
    monkeypatch.setattr("gosmart_graphite_agent.api.v1.endpoints.chat.session_service", mem_sessions)
    monkeypatch.setattr("gosmart_graphite_agent.web.router.session_service", mem_sessions)

    isolated_registry = mcp_mod.MCPRegistryService(settings=cfg)
    monkeypatch.setattr(mcp_mod, "mcp_registry_service", isolated_registry)
    monkeypatch.setattr("gosmart_graphite_agent.api.v1.endpoints.mcp.mcp_registry_service", isolated_registry)
    monkeypatch.setattr("gosmart_graphite_agent.api.v1.endpoints.health.mcp_registry_service", isolated_registry)
    monkeypatch.setattr("gosmart_graphite_agent.web.router.mcp_registry_service", isolated_registry)

    async def _fake_gen(_sys: str, prompt: str, _tools, _exec) -> str:
        return f"Echo agent reply for: {prompt.splitlines()[-1]}"

    isolated_chat = chat_mod.AgentChatService(
        settings=cfg,
        mcp_registry=isolated_registry,
        sessions=mem_sessions,
        generate_fn=_fake_gen,
    )
    monkeypatch.setattr(chat_mod, "chat_service", isolated_chat)
    monkeypatch.setattr("gosmart_graphite_agent.api.v1.endpoints.chat.chat_service", isolated_chat)

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: cfg
    return TestClient(app)


def test_root_returns_json_for_api_and_redirects_for_browser(test_client: TestClient) -> None:
    api_resp = test_client.get("/", headers={"Accept": "application/json"})
    assert api_resp.status_code == 200
    body = api_resp.json()
    assert body["inference_model"] == "gemini-3.1-flash-lite"

    browser_resp = test_client.get("/", headers={"Accept": "text/html"}, follow_redirects=False)
    assert browser_resp.status_code == 303
    assert browser_resp.headers["location"] == "/login"


def test_login_flow_workspace_and_logout(test_client: TestClient) -> None:
    # Unauthenticated /workspace redirects to /login
    unauth = test_client.get("/workspace", follow_redirects=False)
    assert unauth.status_code == 303
    assert unauth.headers["location"].startswith("/login")

    # Fetch login page + CSRF token
    login_page = test_client.get("/login")
    assert login_page.status_code == 200
    assert "GoSmart Account Sign In" in login_page.text
    csrf = _extract_csrf(login_page.text)

    # Wrong password rejected with 401
    bad = test_client.post(
        "/login",
        data={"identifier": "admin", "password": "wrong", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert bad.status_code == 401

    # Valid Graphite username login sets HttpOnly cookie & redirects to /workspace
    ok = test_client.post(
        "/login",
        data={"identifier": "admin", "password": "GraphitePass123!", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert ok.status_code == 303
    assert ok.headers["location"] == "/workspace"
    assert "gosmart_agent_session" in ok.cookies

    # Workspace renders Antigravity UI shell + clear history confirmation dialog
    ws = test_client.get("/workspace")
    assert ws.status_code == 200
    assert "ag-workspace-root" in ws.text
    assert "ag-clear-dialog" in ws.text
    assert "cytoscape.min.js" in ws.text
    assert "mithril.min.js" in ws.text
    assert "marked.min.js" in ws.text
    assert "dompurify.min.js" in ws.text

    # Logout clears cookie
    ws_csrf = _extract_csrf(ws.text)
    out = test_client.post("/logout", data={"csrf_token": ws_csrf}, follow_redirects=False)
    assert out.status_code == 303
    assert out.headers["location"] == "/login?logged_out=1"


def test_rest_auth_chat_and_soft_delete_history_endpoints(test_client: TestClient) -> None:
    login_resp = test_client.post(
        "/api/v1/auth/login",
        json={"identifier": "admin@gosmart.health", "password": "GraphitePass123!"},
    )
    assert login_resp.status_code == 200
    token = login_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    me = test_client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["email"] == "admin@gosmart.health"

    mcp_resp = test_client.get("/api/v1/mcp/servers", headers=headers)
    assert mcp_resp.status_code == 200
    assert mcp_resp.json()["servers"] == []

    chat_resp = test_client.post(
        "/api/v1/chat",
        headers=headers,
        json={"message": "Check Graphite health", "mode": "auto"},
    )
    assert chat_resp.status_code == 200
    parsed = ChatTurnResponse(**chat_resp.json())
    assert "Echo agent reply" in parsed.reply

    # Submit explicit MCP frustration feedback on the assistant message
    fb_resp = test_client.post(
        f"/api/v1/messages/{parsed.assistant_message.id}/feedback",
        headers=headers,
        json={"rating": "down", "category": "missing_mcp_tool", "note": "Add DICOM C-ECHO tool"},
    )
    assert fb_resp.status_code == 201
    assert fb_resp.json()["category"] == "missing_mcp_tool"
    assert fb_resp.json()["message_id"] == parsed.assistant_message.id

    # Unknown message returns 404
    missing_fb = test_client.post(
        "/api/v1/messages/nonexistent-msg-id/feedback",
        headers=headers,
        json={"rating": "up", "category": "helpful"},
    )
    assert missing_fb.status_code == 404

    # Session appears in user's history
    sessions_resp = test_client.get("/api/v1/sessions", headers=headers)
    assert sessions_resp.status_code == 200
    assert len(sessions_resp.json()) == 1
    sid = sessions_resp.json()[0]["id"]

    # Clear all sessions (auditable soft-delete)
    clear_resp = test_client.delete("/api/v1/sessions", headers=headers)
    assert clear_resp.status_code == 200
    assert clear_resp.json()["cleared_sessions"] == 1
    assert clear_resp.json()["soft_deleted"] is True

    # Cleared session is now hidden
    assert test_client.get("/api/v1/sessions", headers=headers).json() == []
    assert test_client.get(f"/api/v1/sessions/{sid}", headers=headers).status_code == 404
