"""Integration test verifying Graphite Neo4j auth & per-user soft-delete history with test_id isolation.

Follows AGENTS.md testing policy:
- Deletes ONLY test_id-tagged nodes/relationships BEFORE the test runs.
- Preserves test-generated records AFTER the test completes for manual post-run inspection.
"""

from __future__ import annotations

import asyncio

import pytest

from gosmart_graphite_agent.db.neo4j import Neo4jClient
from gosmart_graphite_agent.db.schema_loader import apply_schema_async
from gosmart_graphite_agent.service.session_service import SessionService
from gosmart_graphite_agent.service.user_service import UserService

TEST_ID = "test_graphite_agent_auth_and_history"


async def _cleanup_prior_test_data(client: Neo4jClient, test_id: str) -> None:
    await client.execute_query(
        """
        MATCH (n {test_id: $test_id})
        DETACH DELETE n
        """,
        {"test_id": test_id},
    )


@pytest.mark.integration
def test_neo4j_graphite_auth_and_soft_delete_history() -> None:
    async def _run() -> None:
        client = Neo4jClient()
        try:
            connected = await client.verify_connectivity()
            if not connected:
                pytest.skip("Neo4j instance is not reachable; skipping live integration test.")

            # Clear ONLY prior records created by this test_id BEFORE running the test
            await _cleanup_prior_test_data(client, TEST_ID)
            await apply_schema_async(client)

            users = UserService(client=client)
            sessions = SessionService(client=client, use_memory_fallback=False)

            created_user = await users.create_local_user(
                username="agent_it_user",
                email="agent_it_user@gosmart.health",
                password="IntegrationPassword123!",
                display_name="Agent Integration User",
                system_roles=["USER"],
                test_id=TEST_ID,
                acted_by=TEST_ID,
            )
            assert created_user["primary_email"] == "agent_it_user@gosmart.health"

            authed = await users.authenticate_local("agent_it_user", "IntegrationPassword123!")
            assert authed is not None
            assert authed["id"] == created_user["id"]

            sess = await sessions.create_session(
                user_id=created_user["id"],
                title="Integration Session",
                acted_by=TEST_ID,
                test_id=TEST_ID,
            )
            await sessions.append_message(
                user_id=created_user["id"],
                session_id=sess.id,
                role="user",
                content="Inspect PACS health",
                acted_by=TEST_ID,
                test_id=TEST_ID,
            )

            clear_res = await sessions.clear_user_sessions(user_id=created_user["id"], acted_by=TEST_ID)
            assert clear_res.cleared_sessions >= 1
            assert clear_res.soft_deleted is True

            # Verify node still exists in Neo4j with Action='DELETE' for auditability
            audit_rows = await client.execute_query(
                "MATCH (s:AgentSession {id: $sid}) RETURN s.Action AS action, s.ActedBy AS acted_by",
                {"sid": sess.id},
            )
            assert audit_rows and audit_rows[0]["action"] == "DELETE"
            assert audit_rows[0]["acted_by"] == TEST_ID
        finally:
            await client.close()

    asyncio.run(_run())
