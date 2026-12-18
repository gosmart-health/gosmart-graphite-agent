"""GoSmart Account user authentication service backed by gosmart-graphite's Neo4j schema."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from gosmart_graphite_agent.core.config import Settings, get_settings
from gosmart_graphite_agent.core.logging import get_logger
from gosmart_graphite_agent.core.security import hash_api_key, hash_password, verify_password
from gosmart_graphite_agent.db.neo4j import Neo4jClient, neo4j_client
from gosmart_graphite_agent.model.auth import (
    AuthenticatorNode,
    HasIdentityRelation,
    IdentityNode,
    UserNode,
    UsesAuthenticatorRelation,
)

logger = get_logger("gosmart_agent.user_service")


def _clean_neo4j_value(val: Any) -> Any:
    """Normalize Neo4j driver temporal/graph types into standard Python primitives."""
    if hasattr(val, "to_native"):
        return val.to_native()
    if isinstance(val, dict):
        return {k: _clean_neo4j_value(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_clean_neo4j_value(v) for v in val]
    return val


class UserService:
    """Service for authenticating GoSmart Accounts against gosmart-graphite's Neo4j database."""

    def __init__(
        self,
        client: Optional[Neo4jClient] = None,
        settings: Optional[Settings] = None,
    ) -> None:
        self.client = client or neo4j_client
        self._settings = settings

    @property
    def settings(self) -> Settings:
        return self._settings or get_settings()

    async def get_user_groups(self, user_id: str) -> List[Dict[str, Any]]:
        """Fetch active organizational Group memberships for ``user_id``."""
        query = """
        MATCH (u:User {id: $user_id})-[r:MEMBER_OF]->(g:Group)
        WHERE (r.Action IS NULL OR r.Action <> 'DELETE')
          AND coalesce(r.status, 'ACTIVE') = 'ACTIVE'
          AND coalesce(g.is_active, true) = true
          AND (g.Action IS NULL OR g.Action <> 'DELETE')
        RETURN g.id AS group_id,
               g.code AS code,
               g.name AS name,
               g.group_type AS group_type,
               coalesce(r.roles, []) AS roles,
               coalesce(r.is_primary, false) AS is_primary
        ORDER BY is_primary DESC, g.name ASC
        """
        try:
            records = await self.client.execute_query(query, {"user_id": user_id})
        except Exception as exc:
            logger.debug("user_groups_lookup_skipped", user_id=user_id, error=str(exc))
            return []
        return [_clean_neo4j_value(rec) for rec in records if rec.get("group_id")]

    async def get_user_by_id(self, user_id: str, *, include_groups: bool = True) -> Optional[Dict[str, Any]]:
        """Retrieve an active, non-deleted GoSmart Account user by deterministic ID."""
        query = """
        MATCH (u:User {id: $user_id})
        WHERE coalesce(u.is_active, true) = true
          AND (u.Action IS NULL OR u.Action <> 'DELETE')
        RETURN properties(u) AS user
        LIMIT 1
        """
        records = await self.client.execute_query(query, {"user_id": user_id})
        if not records or not records[0].get("user"):
            return None
        user_data = _clean_neo4j_value(records[0]["user"])
        if include_groups and user_data.get("id"):
            user_data["groups"] = await self.get_user_groups(str(user_data["id"]))
        return user_data

    async def authenticate_local(
        self,
        identifier: str,
        password: str,
    ) -> Optional[Dict[str, Any]]:
        """Authenticate a GoSmart Account user by local username or primary email and password."""
        norm_identifier = identifier.strip()
        norm_email = norm_identifier.lower()
        if not norm_identifier or not password:
            return None

        query = """
        MATCH (u:User)-[:HAS_IDENTITY]->(i:Identity {provider: 'local'})
              -[:USES_AUTHENTICATOR]->(a:Authenticator {authenticator_type: 'password'})
        WHERE (i.identifier = $identifier OR toLower(i.identifier) = $email OR toLower(u.primary_email) = $email)
          AND coalesce(u.is_active, true) = true
          AND (u.Action IS NULL OR u.Action <> 'DELETE')
          AND (a.Action IS NULL OR a.Action <> 'DELETE')
          AND coalesce(a.is_revoked, false) = false
        RETURN properties(u) AS user, properties(a) AS authenticator, a.id AS auth_id
        LIMIT 1
        """
        records = await self.client.execute_query(
            query,
            {"identifier": norm_identifier, "email": norm_email},
        )
        if not records:
            return None

        record = records[0]
        user_data = _clean_neo4j_value(record.get("user"))
        auth_data = _clean_neo4j_value(record.get("authenticator"))
        if not user_data or not auth_data or not auth_data.get("secret_hash"):
            return None

        if not verify_password(password, str(auth_data["secret_hash"])):
            return None

        auth_id = record.get("auth_id")
        if auth_id:
            try:
                await self.client.execute_query(
                    """
                    MATCH (a:Authenticator {id: $auth_id})
                    SET a.last_used_at = datetime({timezone: 'UTC'})
                    """,
                    {"auth_id": auth_id},
                )
            except Exception as exc:
                logger.warning("authenticator_last_used_update_failed", auth_id=auth_id, error=str(exc))

        if user_data.get("id"):
            user_data["groups"] = await self.get_user_groups(str(user_data["id"]))
        return user_data

    async def authenticate_api_key(self, raw_api_key: str) -> Optional[Dict[str, Any]]:
        """Authenticate a GoSmart Account user via an API key stored in gosmart-graphite's Neo4j."""
        if not raw_api_key or not raw_api_key.strip():
            return None
        key_hash = hash_api_key(raw_api_key.strip())

        query = """
        MATCH (u:User)-[:HAS_AUTHENTICATOR]->(a:Authenticator {authenticator_type: 'api_key', secret_hash: $key_hash})
        WHERE coalesce(u.is_active, true) = true
          AND (u.Action IS NULL OR u.Action <> 'DELETE')
          AND (a.Action IS NULL OR a.Action <> 'DELETE')
          AND coalesce(a.is_revoked, false) = false
          AND (a.expires_at IS NULL OR datetime(a.expires_at) > datetime({timezone: 'UTC'}))
        SET a.last_used_at = datetime({timezone: 'UTC'})
        RETURN properties(u) AS user, properties(a) AS authenticator
        LIMIT 1
        """
        records = await self.client.execute_query(query, {"key_hash": key_hash})
        if not records or not records[0].get("user"):
            return None

        user_data = _clean_neo4j_value(records[0]["user"])
        auth_data = _clean_neo4j_value(records[0].get("authenticator") or {})
        user_data["api_key_scopes"] = auth_data.get("scopes", ["*"])
        user_data["api_key_name"] = auth_data.get("name")
        if user_data.get("id"):
            user_data["groups"] = await self.get_user_groups(str(user_data["id"]))
        return user_data

    async def create_local_user(
        self,
        *,
        username: str,
        email: str,
        password: str,
        display_name: Optional[str] = None,
        system_roles: Optional[List[str]] = None,
        test_id: Optional[str] = None,
        acted_by: str = "system",
    ) -> Dict[str, Any]:
        """Create a Graphite-compatible local user + identity + password authenticator idempotently."""
        normalized_email = email.strip().lower()
        normalized_username = username.strip()
        resolved_name = (display_name or "").strip() or normalized_username
        roles = system_roles or ["USER"]

        user_node = UserNode(
            display_name=resolved_name,
            primary_email=normalized_email,
            is_active=True,
            is_shadow=False,
            system_roles=roles,
            test_id=test_id,
            ActedBy=acted_by,
        )
        identity_node = IdentityNode(
            provider="local",
            external_sub=normalized_username,
            identifier=normalized_username,
            email=normalized_email,
            email_verified=True,
            test_id=test_id,
            ActedBy=acted_by,
        )
        auth_node = AuthenticatorNode(
            authenticator_type="password",
            secret_hash=hash_password(password),
            name="Primary Password",
            test_id=test_id,
            ActedBy=acted_by,
        )
        rel_hi = HasIdentityRelation(
            start_node_id=user_node.id,
            end_node_id=identity_node.id,
            test_id=test_id,
            ActedBy=acted_by,
        )
        rel_ua = UsesAuthenticatorRelation(
            start_node_id=identity_node.id,
            end_node_id=auth_node.id,
            test_id=test_id,
            ActedBy=acted_by,
        )

        query = """
        MERGE (u:User {id: $user.id})
        ON CREATE SET u.display_name = $user.display_name,
                      u.primary_email = $user.primary_email,
                      u.is_active = $user.is_active,
                      u.is_shadow = $user.is_shadow,
                      u.system_roles = $user.system_roles,
                      u.test_id = $user.test_id,
                      u.Action = 'CREATE',
                      u.ActedAt = datetime({timezone: 'UTC'}),
                      u.ActedBy = $user.ActedBy,
                      u.CreatedAt = datetime({timezone: 'UTC'})
        ON MATCH SET  u.display_name = $user.display_name,
                      u.is_active = $user.is_active,
                      u.system_roles = $user.system_roles,
                      u.test_id = coalesce($user.test_id, u.test_id),
                      u.Action = 'UPDATE',
                      u.ActedAt = datetime({timezone: 'UTC'}),
                      u.ActedBy = $user.ActedBy,
                      u.UpdatedAt = datetime({timezone: 'UTC'})

        MERGE (i:Identity {id: $identity.id})
        ON CREATE SET i.provider = $identity.provider,
                      i.external_sub = $identity.external_sub,
                      i.identifier = $identity.identifier,
                      i.email = $identity.email,
                      i.email_verified = $identity.email_verified,
                      i.test_id = $identity.test_id,
                      i.Action = 'CREATE',
                      i.ActedAt = datetime({timezone: 'UTC'}),
                      i.ActedBy = $identity.ActedBy,
                      i.CreatedAt = datetime({timezone: 'UTC'})

        MERGE (a:Authenticator {id: $auth.id})
        ON CREATE SET a.authenticator_type = $auth.authenticator_type,
                      a.secret_hash = $auth.secret_hash,
                      a.name = $auth.name,
                      a.scopes = $auth.scopes,
                      a.test_id = $auth.test_id,
                      a.Action = 'CREATE',
                      a.ActedAt = datetime({timezone: 'UTC'}),
                      a.ActedBy = $auth.ActedBy,
                      a.CreatedAt = datetime({timezone: 'UTC'})

        MERGE (u)-[r_hi:HAS_IDENTITY {id: $rel_hi.id}]->(i)
        ON CREATE SET r_hi.test_id = $rel_hi.test_id,
                      r_hi.Action = 'CREATE',
                      r_hi.ActedAt = datetime({timezone: 'UTC'}),
                      r_hi.ActedBy = $rel_hi.ActedBy,
                      r_hi.CreatedAt = datetime({timezone: 'UTC'})

        MERGE (i)-[r_ua:USES_AUTHENTICATOR {id: $rel_ua.id}]->(a)
        ON CREATE SET r_ua.test_id = $rel_ua.test_id,
                      r_ua.Action = 'CREATE',
                      r_ua.ActedAt = datetime({timezone: 'UTC'}),
                      r_ua.ActedBy = $rel_ua.ActedBy,
                      r_ua.CreatedAt = datetime({timezone: 'UTC'})

        RETURN properties(u) AS user
        """
        params = {
            "user": {
                "id": user_node.id,
                "display_name": user_node.display_name,
                "primary_email": user_node.primary_email,
                "is_active": user_node.is_active,
                "is_shadow": user_node.is_shadow,
                "system_roles": user_node.system_roles,
                "test_id": user_node.test_id,
                "ActedBy": user_node.ActedBy,
            },
            "identity": {
                "id": identity_node.id,
                "provider": identity_node.provider,
                "external_sub": identity_node.external_sub,
                "identifier": identity_node.identifier,
                "email": identity_node.email,
                "email_verified": identity_node.email_verified,
                "test_id": identity_node.test_id,
                "ActedBy": identity_node.ActedBy,
            },
            "auth": {
                "id": auth_node.id,
                "authenticator_type": auth_node.authenticator_type,
                "secret_hash": auth_node.secret_hash,
                "name": auth_node.name,
                "scopes": auth_node.scopes,
                "test_id": auth_node.test_id,
                "ActedBy": auth_node.ActedBy,
            },
            "rel_hi": {
                "id": rel_hi.id,
                "test_id": rel_hi.test_id,
                "ActedBy": rel_hi.ActedBy,
            },
            "rel_ua": {
                "id": rel_ua.id,
                "test_id": rel_ua.test_id,
                "ActedBy": rel_ua.ActedBy,
            },
        }
        records = await self.client.execute_query(query, params)
        return _clean_neo4j_value(records[0]["user"]) if records and records[0].get("user") else {}

    async def ensure_bootstrap_admin(self, settings: Optional[Settings] = None) -> Optional[Dict[str, Any]]:
        """Opt-in bootstrap of an initial PLATFORM_ADMIN account (only when BOOTSTRAP_ADMIN=true)."""
        cfg = settings or self.settings
        if not cfg.BOOTSTRAP_ADMIN:
            return None
        if not cfg.INITIAL_ADMIN_EMAIL or not cfg.INITIAL_ADMIN_PASSWORD:
            logger.warning("bootstrap_admin_skipped_missing_credentials")
            return None
        pwd = cfg.INITIAL_ADMIN_PASSWORD.get_secret_value().strip()
        if not pwd:
            return None
        user = await self.create_local_user(
            username=cfg.INITIAL_ADMIN_USERNAME,
            email=cfg.INITIAL_ADMIN_EMAIL,
            password=pwd,
            display_name=cfg.INITIAL_ADMIN_DISPLAY_NAME,
            system_roles=["PLATFORM_ADMIN", "USER"],
            acted_by="agent_bootstrap",
        )
        logger.info("bootstrap_admin_ready", email=cfg.INITIAL_ADMIN_EMAIL)
        return user


user_service = UserService()
