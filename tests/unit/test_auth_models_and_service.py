"""Unit tests for Graphite-compatible auth models, deterministic UUIDv5 namespace, and UserService."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any, Dict, List, Optional

from gosmart_graphite_agent.core.config import Settings
from gosmart_graphite_agent.core.security import hash_api_key, hash_password
from gosmart_graphite_agent.model.auditable import DICOM_GRAPH_NAMESPACE, generate_deterministic_id
from gosmart_graphite_agent.model.auth import IdentityNode, UserNode
from gosmart_graphite_agent.service.user_service import UserService


class _FakeNeo4jClient:
    def __init__(self, responses: Optional[List[List[Dict[str, Any]]]] = None) -> None:
        self.responses = list(responses or [])
        self.calls: List[tuple[str, Dict[str, Any]]] = []

    async def execute_query(self, query: str, parameters: Optional[Dict[str, Any]] = None, **_kwargs: Any):
        self.calls.append((query, dict(parameters or {})))
        if self.responses:
            return self.responses.pop(0)
        return []


def test_deterministic_id_matches_gosmart_graphite_namespace() -> None:
    expected_ns = uuid.uuid5(uuid.NAMESPACE_DNS, "gosmart.dicom.graph")
    assert DICOM_GRAPH_NAMESPACE == expected_ns

    user = UserNode(display_name="Admin", primary_email="Admin@GoSmart.Health ")
    expected_id = generate_deterministic_id(
        {"entity": "User", "primary_email": "admin@gosmart.health"},
        namespace=expected_ns,
    )
    assert user.id == expected_id
    assert user.primary_email == "admin@gosmart.health"

    ident = IdentityNode(provider="LOCAL", external_sub="admin", identifier="admin")
    assert ident.provider == "local"
    assert ident.id == generate_deterministic_id(
        {"entity": "Identity", "provider": "local", "external_sub": "admin"},
        namespace=expected_ns,
    )


def test_authenticate_local_accepts_username_or_email() -> None:
    pwd_hash = hash_password("SecretPass123!")
    fake_db = _FakeNeo4jClient(
        responses=[
            [
                {
                    "user": {
                        "id": "u-1",
                        "primary_email": "admin@gosmart.health",
                        "display_name": "System Administrator",
                        "is_active": True,
                        "system_roles": ["PLATFORM_ADMIN"],
                    },
                    "authenticator": {"id": "a-1", "secret_hash": pwd_hash},
                    "auth_id": "a-1",
                }
            ],
            [],  # last_used_at update
            [{"group_id": "g-1", "code": "GOSMART", "name": "GoSmart", "roles": ["Admin"], "is_primary": True}],
        ]
    )
    svc = UserService(client=fake_db)  # type: ignore[arg-type]

    result = asyncio.run(svc.authenticate_local("admin", "SecretPass123!"))
    assert result is not None
    assert result["id"] == "u-1"
    assert result["groups"][0]["code"] == "GOSMART"
    assert fake_db.calls[0][1]["identifier"] == "admin"
    assert fake_db.calls[0][1]["email"] == "admin"


def test_authenticate_local_rejects_wrong_password() -> None:
    pwd_hash = hash_password("CorrectPass!")
    fake_db = _FakeNeo4jClient(
        responses=[
            [
                {
                    "user": {"id": "u-1", "primary_email": "admin@gosmart.health", "is_active": True},
                    "authenticator": {"id": "a-1", "secret_hash": pwd_hash},
                    "auth_id": "a-1",
                }
            ]
        ]
    )
    svc = UserService(client=fake_db)  # type: ignore[arg-type]
    assert asyncio.run(svc.authenticate_local("admin@gosmart.health", "WrongPass!")) is None


def test_authenticate_api_key_hashes_and_returns_scopes() -> None:
    raw_key = "gs_live_12345678_secretvalue"
    fake_db = _FakeNeo4jClient(
        responses=[
            [
                {
                    "user": {"id": "u-2", "primary_email": "ops@gosmart.health", "is_active": True},
                    "authenticator": {"name": "CI Bot", "scopes": ["read", "admin"]},
                }
            ],
            [],  # groups
        ]
    )
    svc = UserService(client=fake_db)  # type: ignore[arg-type]
    user = asyncio.run(svc.authenticate_api_key(raw_key))
    assert user is not None
    assert user["api_key_scopes"] == ["read", "admin"]
    assert fake_db.calls[0][1]["key_hash"] == hash_api_key(raw_key)


def test_bootstrap_admin_is_opt_in_only() -> None:
    fake_db = _FakeNeo4jClient()
    cfg = Settings(_env_file=None, BOOTSTRAP_ADMIN=False, INITIAL_ADMIN_PASSWORD="SomePassword123!")
    svc = UserService(client=fake_db, settings=cfg)  # type: ignore[arg-type]

    assert asyncio.run(svc.ensure_bootstrap_admin()) is None
    assert fake_db.calls == []
