"""Per-user chat session & message persistence with auditable soft-delete in Neo4j + DEV_MODE fallback."""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional, Sequence

from gosmart_graphite_agent.core.config import Settings, get_settings
from gosmart_graphite_agent.core.logging import get_logger
from gosmart_graphite_agent.db.neo4j import Neo4jClient, neo4j_client
from gosmart_graphite_agent.model.chat import (
    AgentFeedbackNode,
    AgentMessageNode,
    AgentSessionNode,
    ChatMessageOut,
    DisplayBlock,
    DisplayMode,
    FeedbackCategory,
    FeedbackRating,
    FeedbackResponse,
    FrictionSignal,
    HasAgentSessionRelation,
    HasFeedbackRelation,
    HasMessageRelation,
    SessionClearResponse,
    SessionDetail,
    SessionSummary,
)
from gosmart_graphite_agent.model.mcp_registry import MCPToolCallTrace

logger = get_logger("gosmart_agent.session_service")


def _to_iso_str(val: Any) -> Optional[str]:
    if val is None:
        return None
    if hasattr(val, "to_native"):
        val = val.to_native()
    if isinstance(val, datetime):
        return val.isoformat()
    return str(val)


def _safe_parse_blocks(raw_json: Optional[str]) -> List[DisplayBlock]:
    if not raw_json:
        return []
    try:
        items = json.loads(raw_json)
        if isinstance(items, list):
            return [DisplayBlock(**item) for item in items if isinstance(item, dict)]
    except Exception:
        pass
    return []


def _safe_parse_tool_calls(raw_json: Optional[str]) -> List[MCPToolCallTrace]:
    if not raw_json:
        return []
    try:
        items = json.loads(raw_json)
        if isinstance(items, list):
            return [MCPToolCallTrace(**item) for item in items if isinstance(item, dict)]
    except Exception:
        pass
    return []


def _safe_parse_friction_signals(raw_json: Optional[str]) -> List[FrictionSignal]:
    if not raw_json:
        return []
    try:
        items = json.loads(raw_json)
        if isinstance(items, list):
            return [FrictionSignal(**item) for item in items if isinstance(item, dict)]
    except Exception:
        pass
    return []


def _derive_session_title(message: str, max_len: int = 56) -> str:
    cleaned = " ".join(message.strip().split())
    if not cleaned:
        return "New Session"
    if len(cleaned) <= max_len:
        return cleaned
    return f"{cleaned[: max_len - 1]}…"


class SessionService:
    """Manages strictly per-user AgentSession & AgentMessage history with auditable soft-delete."""

    def __init__(
        self,
        *,
        client: Optional[Neo4jClient] = None,
        settings: Optional[Settings] = None,
        use_memory_fallback: Optional[bool] = None,
    ) -> None:
        self.client = client or neo4j_client
        self._settings = settings
        self._force_memory = use_memory_fallback
        self._mem_lock = threading.Lock()
        # In-memory fallback structure (strictly per user_id, honors Action='DELETE' soft-delete semantics):
        # _mem_sessions[session_id] = dict(...)
        # _mem_messages[session_id] = [dict(...), ...]
        self._mem_sessions: Dict[str, Dict[str, Any]] = {}
        self._mem_messages: Dict[str, List[Dict[str, Any]]] = {}
        self._mem_feedback: Dict[str, Dict[str, Any]] = {}

    @property
    def settings(self) -> Settings:
        return self._settings or get_settings()

    def _allow_memory_fallback(self) -> bool:
        if self._force_memory is not None:
            return self._force_memory
        return bool(self.settings.DEV_MODE)

    def _mem_create_session(
        self,
        *,
        user_id: str,
        title: str,
        mode: DisplayMode,
        acted_by: str,
        test_id: Optional[str],
    ) -> SessionSummary:
        now_iso = datetime.now(timezone.utc).isoformat()
        node = AgentSessionNode(
            user_id=user_id,
            session_key=str(uuid.uuid4()),
            title=title,
            mode=mode,
            ActedBy=acted_by,
            test_id=test_id,
        )
        record = {
            "id": node.id,
            "user_id": user_id,
            "session_key": node.session_key,
            "title": title,
            "mode": mode,
            "Action": "CREATE",
            "ActedBy": acted_by,
            "ActedAt": now_iso,
            "CreatedAt": now_iso,
            "UpdatedAt": now_iso,
            "test_id": test_id,
        }
        with self._mem_lock:
            self._mem_sessions[node.id] = record
            self._mem_messages.setdefault(node.id, [])
        return SessionSummary(
            id=node.id,
            title=title,
            mode=mode,
            message_count=0,
            created_at=now_iso,
            updated_at=now_iso,
        )

    def _mem_list_sessions(self, user_id: str) -> List[SessionSummary]:
        with self._mem_lock:
            results: List[SessionSummary] = []
            for sess in self._mem_sessions.values():
                if sess["user_id"] != user_id or sess.get("Action") == "DELETE":
                    continue
                msgs = [m for m in self._mem_messages.get(sess["id"], []) if m.get("Action") != "DELETE"]
                results.append(
                    SessionSummary(
                        id=sess["id"],
                        title=sess["title"],
                        mode=sess["mode"],
                        message_count=len(msgs),
                        created_at=sess.get("CreatedAt"),
                        updated_at=sess.get("UpdatedAt"),
                    )
                )
            results.sort(key=lambda s: s.updated_at or s.created_at or "", reverse=True)
            return results

    def _mem_get_session(self, user_id: str, session_id: str) -> Optional[SessionDetail]:
        with self._mem_lock:
            sess = self._mem_sessions.get(session_id)
            if not sess or sess["user_id"] != user_id or sess.get("Action") == "DELETE":
                return None
            msgs = [m for m in self._mem_messages.get(session_id, []) if m.get("Action") != "DELETE"]
            msgs.sort(key=lambda m: int(m["sequence"]))
            out_msgs = [
                ChatMessageOut(
                    id=m["id"],
                    session_id=session_id,
                    sequence=int(m["sequence"]),
                    role=m["role"],
                    content=m["content"],
                    model=m.get("model"),
                    provider=m.get("provider"),
                    mode=m.get("mode", "auto"),
                    blocks=_safe_parse_blocks(m.get("blocks_json")),
                    tool_calls=_safe_parse_tool_calls(m.get("tool_calls_json")),
                    friction_signals=_safe_parse_friction_signals(m.get("friction_signals_json")),
                    created_at=m.get("CreatedAt"),
                )
                for m in msgs
            ]
            return SessionDetail(
                id=sess["id"],
                title=sess["title"],
                mode=sess["mode"],
                message_count=len(out_msgs),
                created_at=sess.get("CreatedAt"),
                updated_at=sess.get("UpdatedAt"),
                messages=out_msgs,
            )

    def _mem_append_message(
        self,
        *,
        user_id: str,
        session_id: str,
        role: Literal["user", "assistant"],
        content: str,
        mode: DisplayMode,
        model: Optional[str],
        provider: Optional[str],
        blocks: Sequence[DisplayBlock],
        tool_calls: Sequence[MCPToolCallTrace],
        friction_signals: Sequence[FrictionSignal],
        acted_by: str,
        test_id: Optional[str],
    ) -> ChatMessageOut:
        now_iso = datetime.now(timezone.utc).isoformat()
        blocks_json = json.dumps([b.model_dump() for b in blocks])
        tool_calls_json = json.dumps([t.model_dump() for t in tool_calls])
        friction_signals_json = json.dumps([f.model_dump() for f in friction_signals])
        with self._mem_lock:
            sess = self._mem_sessions.get(session_id)
            if not sess or sess["user_id"] != user_id or sess.get("Action") == "DELETE":
                raise KeyError(f"Session '{session_id}' not found for user.")
            existing_msgs = self._mem_messages.setdefault(session_id, [])
            next_seq = max((int(m["sequence"]) for m in existing_msgs), default=0) + 1
            msg_node = AgentMessageNode(
                session_id=session_id,
                user_id=user_id,
                sequence=next_seq,
                role=role,
                content=content,
                model=model,
                provider=provider,
                mode=mode,
                blocks_json=blocks_json,
                tool_calls_json=tool_calls_json,
                friction_signals_json=friction_signals_json,
                ActedBy=acted_by,
                test_id=test_id,
            )
            msg_rec = {
                "id": msg_node.id,
                "session_id": session_id,
                "user_id": user_id,
                "sequence": next_seq,
                "role": role,
                "content": content,
                "model": model,
                "provider": provider,
                "mode": mode,
                "blocks_json": blocks_json,
                "tool_calls_json": tool_calls_json,
                "friction_signals_json": friction_signals_json,
                "Action": "CREATE",
                "ActedBy": acted_by,
                "ActedAt": now_iso,
                "CreatedAt": now_iso,
                "test_id": test_id,
            }
            existing_msgs.append(msg_rec)
            if role == "user" and sess["title"] == "New Session":
                sess["title"] = _derive_session_title(content)
            sess["mode"] = mode
            sess["UpdatedAt"] = now_iso
            sess["ActedAt"] = now_iso
            sess["ActedBy"] = acted_by

        return ChatMessageOut(
            id=msg_node.id,
            session_id=session_id,
            sequence=next_seq,
            role=role,
            content=content,
            model=model,
            provider=provider,
            mode=mode,
            blocks=list(blocks),
            tool_calls=list(tool_calls),
            friction_signals=list(friction_signals),
            created_at=now_iso,
        )

    def _mem_soft_delete_session(self, *, user_id: str, session_id: str, acted_by: str) -> SessionClearResponse:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._mem_lock:
            sess = self._mem_sessions.get(session_id)
            if not sess or sess["user_id"] != user_id or sess.get("Action") == "DELETE":
                return SessionClearResponse(cleared_sessions=0, cleared_messages=0, soft_deleted=True)
            sess["Action"] = "DELETE"
            sess["ActedAt"] = now_iso
            sess["ActedBy"] = acted_by
            sess["UpdatedAt"] = now_iso
            cleared_msgs = 0
            for msg in self._mem_messages.get(session_id, []):
                if msg.get("Action") != "DELETE":
                    msg["Action"] = "DELETE"
                    msg["ActedAt"] = now_iso
                    msg["ActedBy"] = acted_by
                    msg["UpdatedAt"] = now_iso
                    cleared_msgs += 1
            return SessionClearResponse(cleared_sessions=1, cleared_messages=cleared_msgs, soft_deleted=True)

    def _mem_clear_user_sessions(self, *, user_id: str, acted_by: str) -> SessionClearResponse:
        now_iso = datetime.now(timezone.utc).isoformat()
        cleared_sessions = 0
        cleared_messages = 0
        with self._mem_lock:
            for sid, sess in self._mem_sessions.items():
                if sess["user_id"] != user_id or sess.get("Action") == "DELETE":
                    continue
                sess["Action"] = "DELETE"
                sess["ActedAt"] = now_iso
                sess["ActedBy"] = acted_by
                sess["UpdatedAt"] = now_iso
                cleared_sessions += 1
                for msg in self._mem_messages.get(sid, []):
                    if msg.get("Action") != "DELETE":
                        msg["Action"] = "DELETE"
                        msg["ActedAt"] = now_iso
                        msg["ActedBy"] = acted_by
                        msg["UpdatedAt"] = now_iso
                        cleared_messages += 1
        return SessionClearResponse(
            cleared_sessions=cleared_sessions,
            cleared_messages=cleared_messages,
            soft_deleted=True,
        )

    async def create_session(
        self,
        *,
        user_id: str,
        title: Optional[str] = None,
        mode: DisplayMode = "auto",
        acted_by: str = "user",
        test_id: Optional[str] = None,
    ) -> SessionSummary:
        """Create a new per-user AgentSession node linked to (:User {id: $user_id})."""
        clean_title = (title or "").strip() or "New Session"
        if self._force_memory is True:
            return self._mem_create_session(
                user_id=user_id,
                title=clean_title,
                mode=mode,
                acted_by=acted_by,
                test_id=test_id,
            )

        node = AgentSessionNode(
            user_id=user_id,
            session_key=str(uuid.uuid4()),
            title=clean_title,
            mode=mode,
            ActedBy=acted_by,
            test_id=test_id,
        )
        rel = HasAgentSessionRelation(
            start_node_id=user_id,
            end_node_id=node.id,
            ActedBy=acted_by,
            test_id=test_id,
        )
        query = """
        MATCH (u:User {id: $user_id})
        MERGE (s:AgentSession {id: $session.id})
        ON CREATE SET s.user_id = $user_id,
                      s.session_key = $session.session_key,
                      s.title = $session.title,
                      s.mode = $session.mode,
                      s.test_id = $session.test_id,
                      s.Action = 'CREATE',
                      s.ActedAt = datetime({timezone: 'UTC'}),
                      s.ActedBy = $acted_by,
                      s.CreatedAt = datetime({timezone: 'UTC'}),
                      s.UpdatedAt = datetime({timezone: 'UTC'})
        MERGE (u)-[r:HAS_AGENT_SESSION {id: $rel_id}]->(s)
        ON CREATE SET r.test_id = $session.test_id,
                      r.Action = 'CREATE',
                      r.ActedAt = datetime({timezone: 'UTC'}),
                      r.ActedBy = $acted_by,
                      r.CreatedAt = datetime({timezone: 'UTC'})
        RETURN s.id AS id, s.title AS title, s.mode AS mode,
               s.CreatedAt AS created_at, s.UpdatedAt AS updated_at
        """
        params = {
            "user_id": user_id,
            "session": {
                "id": node.id,
                "session_key": node.session_key,
                "title": node.title,
                "mode": node.mode,
                "test_id": test_id,
            },
            "rel_id": rel.id,
            "acted_by": acted_by,
        }
        try:
            records = await self.client.execute_query(query, params)
            if records:
                rec = records[0]
                return SessionSummary(
                    id=str(rec["id"]),
                    title=str(rec["title"]),
                    mode=rec.get("mode") or "auto",
                    message_count=0,
                    created_at=_to_iso_str(rec.get("created_at")),
                    updated_at=_to_iso_str(rec.get("updated_at")),
                )
        except Exception as exc:
            if not self._allow_memory_fallback():
                raise
            logger.warning("session_create_neo4j_fallback", user_id=user_id, error=str(exc))

        return self._mem_create_session(
            user_id=user_id,
            title=clean_title,
            mode=mode,
            acted_by=acted_by,
            test_id=test_id,
        )

    async def list_sessions(self, *, user_id: str, limit: int = 50) -> List[SessionSummary]:
        """List non-deleted AgentSessions belonging exclusively to ``user_id``."""
        if self._force_memory is True:
            return self._mem_list_sessions(user_id)[:limit]

        query = """
        MATCH (u:User {id: $user_id})-[:HAS_AGENT_SESSION]->(s:AgentSession)
        WHERE s.user_id = $user_id
          AND (s.Action IS NULL OR s.Action <> 'DELETE')
        OPTIONAL MATCH (s)-[:HAS_MESSAGE]->(m:AgentMessage)
        WHERE (m.Action IS NULL OR m.Action <> 'DELETE')
        RETURN s.id AS id,
               s.title AS title,
               coalesce(s.mode, 'auto') AS mode,
               count(m) AS message_count,
               s.CreatedAt AS created_at,
               coalesce(s.UpdatedAt, s.CreatedAt) AS updated_at
        ORDER BY updated_at DESC
        LIMIT $limit
        """
        try:
            records = await self.client.execute_query(query, {"user_id": user_id, "limit": limit})
            return [
                SessionSummary(
                    id=str(r["id"]),
                    title=str(r.get("title") or "New Session"),
                    mode=r.get("mode") or "auto",
                    message_count=int(r.get("message_count") or 0),
                    created_at=_to_iso_str(r.get("created_at")),
                    updated_at=_to_iso_str(r.get("updated_at")),
                )
                for r in records
            ]
        except Exception as exc:
            if not self._allow_memory_fallback():
                raise
            logger.warning("session_list_neo4j_fallback", user_id=user_id, error=str(exc))
            return self._mem_list_sessions(user_id)[:limit]

    async def get_session(self, *, user_id: str, session_id: str) -> Optional[SessionDetail]:
        """Fetch a single non-deleted AgentSession + messages owned by ``user_id``."""
        if self._force_memory is True:
            return self._mem_get_session(user_id, session_id)

        sess_query = """
        MATCH (u:User {id: $user_id})-[:HAS_AGENT_SESSION]->(s:AgentSession {id: $session_id})
        WHERE s.user_id = $user_id
          AND (s.Action IS NULL OR s.Action <> 'DELETE')
        RETURN s.id AS id, s.title AS title, coalesce(s.mode, 'auto') AS mode,
               s.CreatedAt AS created_at, coalesce(s.UpdatedAt, s.CreatedAt) AS updated_at
        LIMIT 1
        """
        msg_query = """
        MATCH (s:AgentSession {id: $session_id, user_id: $user_id})-[:HAS_MESSAGE]->(m:AgentMessage)
        WHERE (m.Action IS NULL OR m.Action <> 'DELETE')
        RETURN m.id AS id, m.session_id AS session_id, m.sequence AS sequence,
               m.role AS role, m.content AS content, m.model AS model, m.provider AS provider,
               coalesce(m.mode, 'auto') AS mode, m.blocks_json AS blocks_json,
               m.tool_calls_json AS tool_calls_json,
               m.friction_signals_json AS friction_signals_json, m.CreatedAt AS created_at
        ORDER BY m.sequence ASC
        """
        try:
            sess_recs = await self.client.execute_query(sess_query, {"user_id": user_id, "session_id": session_id})
            if not sess_recs:
                return None
            rec = sess_recs[0]
            msg_recs = await self.client.execute_query(msg_query, {"user_id": user_id, "session_id": session_id})
            messages = [
                ChatMessageOut(
                    id=str(m["id"]),
                    session_id=str(m["session_id"]),
                    sequence=int(m["sequence"]),
                    role=m["role"],
                    content=str(m["content"]),
                    model=m.get("model"),
                    provider=m.get("provider"),
                    mode=m.get("mode") or "auto",
                    blocks=_safe_parse_blocks(m.get("blocks_json")),
                    tool_calls=_safe_parse_tool_calls(m.get("tool_calls_json")),
                    friction_signals=_safe_parse_friction_signals(m.get("friction_signals_json")),
                    created_at=_to_iso_str(m.get("created_at")),
                )
                for m in msg_recs
            ]
            return SessionDetail(
                id=str(rec["id"]),
                title=str(rec.get("title") or "New Session"),
                mode=rec.get("mode") or "auto",
                message_count=len(messages),
                created_at=_to_iso_str(rec.get("created_at")),
                updated_at=_to_iso_str(rec.get("updated_at")),
                messages=messages,
            )
        except Exception as exc:
            if not self._allow_memory_fallback():
                raise
            logger.warning("session_get_neo4j_fallback", user_id=user_id, session_id=session_id, error=str(exc))
            return self._mem_get_session(user_id, session_id)

    async def append_message(
        self,
        *,
        user_id: str,
        session_id: str,
        role: Literal["user", "assistant"],
        content: str,
        mode: DisplayMode = "auto",
        model: Optional[str] = None,
        provider: Optional[str] = None,
        blocks: Sequence[DisplayBlock] = (),
        tool_calls: Sequence[MCPToolCallTrace] = (),
        friction_signals: Sequence[FrictionSignal] = (),
        acted_by: str = "user",
        test_id: Optional[str] = None,
    ) -> ChatMessageOut:
        """Append an auditable AgentMessage to an active session owned by ``user_id``."""
        if self._force_memory is True:
            return self._mem_append_message(
                user_id=user_id,
                session_id=session_id,
                role=role,
                content=content,
                mode=mode,
                model=model,
                provider=provider,
                blocks=blocks,
                tool_calls=tool_calls,
                friction_signals=friction_signals,
                acted_by=acted_by,
                test_id=test_id,
            )

        blocks_json = json.dumps([b.model_dump() for b in blocks])
        tool_calls_json = json.dumps([t.model_dump() for t in tool_calls])
        friction_signals_json = json.dumps([f.model_dump() for f in friction_signals])
        seq_query = """
        MATCH (s:AgentSession {id: $session_id, user_id: $user_id})
        WHERE (s.Action IS NULL OR s.Action <> 'DELETE')
        OPTIONAL MATCH (s)-[:HAS_MESSAGE]->(m:AgentMessage)
        RETURN s.title AS title, coalesce(max(m.sequence), 0) AS max_seq
        """
        try:
            seq_recs = await self.client.execute_query(seq_query, {"session_id": session_id, "user_id": user_id})
            if not seq_recs:
                raise KeyError(f"Session '{session_id}' not found for user.")
            next_seq = int(seq_recs[0].get("max_seq") or 0) + 1
            current_title = str(seq_recs[0].get("title") or "New Session")
            new_title = (
                _derive_session_title(content) if role == "user" and current_title == "New Session" else current_title
            )

            msg_node = AgentMessageNode(
                session_id=session_id,
                user_id=user_id,
                sequence=next_seq,
                role=role,
                content=content,
                model=model,
                provider=provider,
                mode=mode,
                blocks_json=blocks_json,
                tool_calls_json=tool_calls_json,
                friction_signals_json=friction_signals_json,
                ActedBy=acted_by,
                test_id=test_id,
            )
            rel = HasMessageRelation(
                start_node_id=session_id,
                end_node_id=msg_node.id,
                ActedBy=acted_by,
                test_id=test_id,
            )
            write_query = """
            MATCH (s:AgentSession {id: $session_id, user_id: $user_id})
            WHERE (s.Action IS NULL OR s.Action <> 'DELETE')
            SET s.title = $new_title,
                s.mode = $mode,
                s.Action = CASE WHEN s.Action IS NULL THEN 'UPDATE' ELSE s.Action END,
                s.ActedAt = datetime({timezone: 'UTC'}),
                s.ActedBy = $acted_by,
                s.UpdatedAt = datetime({timezone: 'UTC'})
            MERGE (m:AgentMessage {id: $msg.id})
            ON CREATE SET m.session_id = $session_id,
                          m.user_id = $user_id,
                          m.sequence = $msg.sequence,
                          m.role = $msg.role,
                          m.content = $msg.content,
                          m.model = $msg.model,
                          m.provider = $msg.provider,
                          m.mode = $msg.mode,
                          m.blocks_json = $msg.blocks_json,
                          m.tool_calls_json = $msg.tool_calls_json,
                          m.friction_signals_json = $msg.friction_signals_json,
                          m.test_id = $msg.test_id,
                          m.Action = 'CREATE',
                          m.ActedAt = datetime({timezone: 'UTC'}),
                          m.ActedBy = $acted_by,
                          m.CreatedAt = datetime({timezone: 'UTC'})
            MERGE (s)-[r:HAS_MESSAGE {id: $rel_id}]->(m)
            ON CREATE SET r.test_id = $msg.test_id,
                          r.Action = 'CREATE',
                          r.ActedAt = datetime({timezone: 'UTC'}),
                          r.ActedBy = $acted_by,
                          r.CreatedAt = datetime({timezone: 'UTC'})
            RETURN m.CreatedAt AS created_at
            """
            recs = await self.client.execute_query(
                write_query,
                {
                    "session_id": session_id,
                    "user_id": user_id,
                    "new_title": new_title,
                    "mode": mode,
                    "acted_by": acted_by,
                    "rel_id": rel.id,
                    "msg": {
                        "id": msg_node.id,
                        "sequence": next_seq,
                        "role": role,
                        "content": content,
                        "model": model,
                        "provider": provider,
                        "mode": mode,
                        "blocks_json": blocks_json,
                        "tool_calls_json": tool_calls_json,
                        "friction_signals_json": friction_signals_json,
                        "test_id": test_id,
                    },
                },
            )
            created_at = _to_iso_str(recs[0].get("created_at")) if recs else datetime.now(timezone.utc).isoformat()
            return ChatMessageOut(
                id=msg_node.id,
                session_id=session_id,
                sequence=next_seq,
                role=role,
                content=content,
                model=model,
                provider=provider,
                mode=mode,
                blocks=list(blocks),
                tool_calls=list(tool_calls),
                friction_signals=list(friction_signals),
                created_at=created_at,
            )
        except KeyError:
            raise
        except Exception as exc:
            if not self._allow_memory_fallback():
                raise
            logger.warning("session_append_neo4j_fallback", user_id=user_id, session_id=session_id, error=str(exc))
            return self._mem_append_message(
                user_id=user_id,
                session_id=session_id,
                role=role,
                content=content,
                mode=mode,
                model=model,
                provider=provider,
                blocks=blocks,
                tool_calls=tool_calls,
                friction_signals=friction_signals,
                acted_by=acted_by,
                test_id=test_id,
            )

    async def soft_delete_session(
        self,
        *,
        user_id: str,
        session_id: str,
        acted_by: str,
    ) -> SessionClearResponse:
        """Auditable soft-delete (Action='DELETE') of a single session owned by ``user_id``."""
        if self._force_memory is True:
            return self._mem_soft_delete_session(user_id=user_id, session_id=session_id, acted_by=acted_by)

        query = """
        MATCH (u:User {id: $user_id})-[:HAS_AGENT_SESSION]->(s:AgentSession {id: $session_id})
        WHERE s.user_id = $user_id
          AND (s.Action IS NULL OR s.Action <> 'DELETE')
        SET s.Action = 'DELETE',
            s.ActedAt = datetime({timezone: 'UTC'}),
            s.ActedBy = $acted_by,
            s.UpdatedAt = datetime({timezone: 'UTC'})
        WITH s
        OPTIONAL MATCH (s)-[:HAS_MESSAGE]->(m:AgentMessage)
        WHERE (m.Action IS NULL OR m.Action <> 'DELETE')
        SET m.Action = 'DELETE',
            m.ActedAt = datetime({timezone: 'UTC'}),
            m.ActedBy = $acted_by,
            m.UpdatedAt = datetime({timezone: 'UTC'})
        RETURN count(DISTINCT s) AS cleared_sessions, count(DISTINCT m) AS cleared_messages
        """
        try:
            records = await self.client.execute_query(
                query,
                {"user_id": user_id, "session_id": session_id, "acted_by": acted_by},
            )
            if records:
                return SessionClearResponse(
                    cleared_sessions=int(records[0].get("cleared_sessions") or 0),
                    cleared_messages=int(records[0].get("cleared_messages") or 0),
                    soft_deleted=True,
                )
            return SessionClearResponse(cleared_sessions=0, cleared_messages=0, soft_deleted=True)
        except Exception as exc:
            if not self._allow_memory_fallback():
                raise
            logger.warning("session_soft_delete_neo4j_fallback", user_id=user_id, session_id=session_id, error=str(exc))
            return self._mem_soft_delete_session(user_id=user_id, session_id=session_id, acted_by=acted_by)

    async def clear_user_sessions(
        self,
        *,
        user_id: str,
        acted_by: str,
    ) -> SessionClearResponse:
        """Auditable soft-delete (Action='DELETE') of ALL active sessions owned by ``user_id``."""
        if self._force_memory is True:
            return self._mem_clear_user_sessions(user_id=user_id, acted_by=acted_by)

        query = """
        MATCH (u:User {id: $user_id})-[:HAS_AGENT_SESSION]->(s:AgentSession)
        WHERE s.user_id = $user_id
          AND (s.Action IS NULL OR s.Action <> 'DELETE')
        SET s.Action = 'DELETE',
            s.ActedAt = datetime({timezone: 'UTC'}),
            s.ActedBy = $acted_by,
            s.UpdatedAt = datetime({timezone: 'UTC'})
        WITH s
        OPTIONAL MATCH (s)-[:HAS_MESSAGE]->(m:AgentMessage)
        WHERE (m.Action IS NULL OR m.Action <> 'DELETE')
        SET m.Action = 'DELETE',
            m.ActedAt = datetime({timezone: 'UTC'}),
            m.ActedBy = $acted_by,
            m.UpdatedAt = datetime({timezone: 'UTC'})
        RETURN count(DISTINCT s) AS cleared_sessions, count(DISTINCT m) AS cleared_messages
        """
        try:
            records = await self.client.execute_query(query, {"user_id": user_id, "acted_by": acted_by})
            if records:
                return SessionClearResponse(
                    cleared_sessions=int(records[0].get("cleared_sessions") or 0),
                    cleared_messages=int(records[0].get("cleared_messages") or 0),
                    soft_deleted=True,
                )
            return SessionClearResponse(cleared_sessions=0, cleared_messages=0, soft_deleted=True)
        except Exception as exc:
            if not self._allow_memory_fallback():
                raise
            logger.warning("session_clear_all_neo4j_fallback", user_id=user_id, error=str(exc))
            return self._mem_clear_user_sessions(user_id=user_id, acted_by=acted_by)

    def _mem_record_feedback(
        self,
        *,
        user_id: str,
        message_id: str,
        rating: FeedbackRating,
        category: FeedbackCategory,
        note: Optional[str],
        acted_by: str,
        test_id: Optional[str],
    ) -> Optional[FeedbackResponse]:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._mem_lock:
            target_msg = None
            target_sid = None
            for sid, msgs in self._mem_messages.items():
                sess = self._mem_sessions.get(sid)
                if not sess or sess["user_id"] != user_id or sess.get("Action") == "DELETE":
                    continue
                for msg in msgs:
                    if msg["id"] == message_id and msg.get("Action") != "DELETE":
                        target_msg = msg
                        target_sid = sid
                        break
                if target_msg is not None:
                    break
            if target_msg is None or target_sid is None:
                return None

            fb_node = AgentFeedbackNode(
                message_id=message_id,
                session_id=target_sid,
                user_id=user_id,
                rating=rating,
                category=category,
                note=(note or "").strip() or None,
                provider=target_msg.get("provider"),
                model=target_msg.get("model"),
                ActedBy=acted_by,
                test_id=test_id,
            )
            self._mem_feedback[fb_node.id] = {
                "id": fb_node.id,
                "message_id": message_id,
                "session_id": target_sid,
                "user_id": user_id,
                "rating": rating,
                "category": category,
                "note": fb_node.note,
                "provider": fb_node.provider,
                "model": fb_node.model,
                "Action": "CREATE",
                "ActedBy": acted_by,
                "ActedAt": now_iso,
                "CreatedAt": now_iso,
                "test_id": test_id,
            }

        logger.info(
            "agent_feedback_recorded",
            feedback_id=fb_node.id,
            message_id=message_id,
            session_id=target_sid,
            user_id=user_id,
            rating=rating,
            category=category,
            has_note=bool(fb_node.note),
            provider=fb_node.provider,
            model=fb_node.model,
        )
        return FeedbackResponse(
            id=fb_node.id,
            message_id=message_id,
            session_id=target_sid,
            rating=rating,
            category=category,
            note=fb_node.note,
            created_at=now_iso,
        )

    async def record_feedback(
        self,
        *,
        user_id: str,
        message_id: str,
        rating: FeedbackRating,
        category: FeedbackCategory = "other",
        note: Optional[str] = None,
        acted_by: str = "user",
        test_id: Optional[str] = None,
    ) -> Optional[FeedbackResponse]:
        """Persist auditable user feedback / MCP frustration linked to a message owned by ``user_id``."""
        clean_note = (note or "").strip() or None
        if self._force_memory is True:
            return self._mem_record_feedback(
                user_id=user_id,
                message_id=message_id,
                rating=rating,
                category=category,
                note=clean_note,
                acted_by=acted_by,
                test_id=test_id,
            )

        lookup_query = """
        MATCH (u:User {id: $user_id})-[:HAS_AGENT_SESSION]->(s:AgentSession)
              -[:HAS_MESSAGE]->(m:AgentMessage {id: $message_id})
        WHERE s.user_id = $user_id
          AND (s.Action IS NULL OR s.Action <> 'DELETE')
          AND (m.Action IS NULL OR m.Action <> 'DELETE')
        RETURN s.id AS session_id, m.provider AS provider, m.model AS model
        LIMIT 1
        """
        try:
            rows = await self.client.execute_query(lookup_query, {"user_id": user_id, "message_id": message_id})
            if not rows:
                return None
            session_id = str(rows[0]["session_id"])
            provider = rows[0].get("provider")
            model = rows[0].get("model")

            fb_node = AgentFeedbackNode(
                message_id=message_id,
                session_id=session_id,
                user_id=user_id,
                rating=rating,
                category=category,
                note=clean_note,
                provider=provider,
                model=model,
                ActedBy=acted_by,
                test_id=test_id,
            )
            rel = HasFeedbackRelation(
                start_node_id=message_id,
                end_node_id=fb_node.id,
                ActedBy=acted_by,
                test_id=test_id,
            )
            write_query = """
            MATCH (m:AgentMessage {id: $message_id, user_id: $user_id})
            MERGE (f:AgentFeedback {id: $fb.id})
            ON CREATE SET f.message_id = $message_id,
                          f.session_id = $fb.session_id,
                          f.user_id = $user_id,
                          f.rating = $fb.rating,
                          f.category = $fb.category,
                          f.note = $fb.note,
                          f.provider = $fb.provider,
                          f.model = $fb.model,
                          f.test_id = $fb.test_id,
                          f.Action = 'CREATE',
                          f.ActedAt = datetime({timezone: 'UTC'}),
                          f.ActedBy = $acted_by,
                          f.CreatedAt = datetime({timezone: 'UTC'})
            ON MATCH SET  f.rating = $fb.rating,
                          f.category = $fb.category,
                          f.note = $fb.note,
                          f.Action = 'UPDATE',
                          f.ActedAt = datetime({timezone: 'UTC'}),
                          f.ActedBy = $acted_by,
                          f.UpdatedAt = datetime({timezone: 'UTC'})
            MERGE (m)-[r:HAS_FEEDBACK {id: $rel_id}]->(f)
            ON CREATE SET r.test_id = $fb.test_id,
                          r.Action = 'CREATE',
                          r.ActedAt = datetime({timezone: 'UTC'}),
                          r.ActedBy = $acted_by,
                          r.CreatedAt = datetime({timezone: 'UTC'})
            RETURN f.CreatedAt AS created_at
            """
            res = await self.client.execute_query(
                write_query,
                {
                    "message_id": message_id,
                    "user_id": user_id,
                    "rel_id": rel.id,
                    "acted_by": acted_by,
                    "fb": {
                        "id": fb_node.id,
                        "session_id": session_id,
                        "rating": rating,
                        "category": category,
                        "note": clean_note,
                        "provider": provider,
                        "model": model,
                        "test_id": test_id,
                    },
                },
            )
            created_at = _to_iso_str(res[0].get("created_at")) if res else datetime.now(timezone.utc).isoformat()
            logger.info(
                "agent_feedback_recorded",
                feedback_id=fb_node.id,
                message_id=message_id,
                session_id=session_id,
                user_id=user_id,
                rating=rating,
                category=category,
                has_note=bool(clean_note),
                provider=provider,
                model=model,
            )
            return FeedbackResponse(
                id=fb_node.id,
                message_id=message_id,
                session_id=session_id,
                rating=rating,
                category=category,
                note=clean_note,
                created_at=created_at,
            )
        except Exception as exc:
            if not self._allow_memory_fallback():
                raise
            logger.warning("feedback_record_neo4j_fallback", user_id=user_id, message_id=message_id, error=str(exc))
            return self._mem_record_feedback(
                user_id=user_id,
                message_id=message_id,
                rating=rating,
                category=category,
                note=clean_note,
                acted_by=acted_by,
                test_id=test_id,
            )


session_service = SessionService()
