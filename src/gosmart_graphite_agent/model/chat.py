"""Auditable Neo4j session/message models and REST schemas for the Antigravity chat workspace."""

from __future__ import annotations

import uuid
from typing import Any, ClassVar, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from gosmart_graphite_agent.model.auditable import AuditableNode, AuditableRelation
from gosmart_graphite_agent.model.mcp_registry import MCPToolCallTrace

DisplayMode = Literal["auto", "text", "table", "graph", "split"]
DisplayBlockType = Literal["text", "table", "graph", "json"]
FrictionSignalType = Literal[
    "tool_error",
    "zero_tool_fallback",
    "repeated_tool_retry",
    "max_rounds_reached",
    "server_unreachable",
]
FeedbackRating = Literal["up", "down"]
FeedbackCategory = Literal[
    "helpful",
    "missing_mcp_tool",
    "wrong_tool_selected",
    "tool_error_bad_args",
    "ignored_mcp",
    "slow_or_timeout",
    "other",
]


class FrictionSignal(BaseModel):
    """Automatic PHI-safe MCP friction indicator captured during an agent turn."""

    signal_type: FrictionSignalType = Field(..., description="Category of detected MCP friction")
    server_name: Optional[str] = Field(default=None, description="Related MCP server name, if applicable")
    tool_name: Optional[str] = Field(default=None, description="Related MCP tool name, if applicable")
    detail: str = Field(..., description="Concise PHI-safe diagnostic summary for MCP improvement")


class DisplayBlock(BaseModel):
    """Structured visual block rendered in the workspace's top response area."""

    block_type: DisplayBlockType = Field(..., description="Block renderer type: text, table, graph, or json")
    title: Optional[str] = Field(default=None, description="Optional panel heading")
    text: Optional[str] = Field(default=None, description="Narrative or markdown content for text blocks")
    columns: List[str] = Field(default_factory=list, description="Ordered column headers for table blocks")
    rows: List[Dict[str, Any]] = Field(default_factory=list, description="Row records for table blocks")
    nodes: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Cytoscape-compatible node entries ({'data': {'id': ..., 'label': ..., 'type': ...}})",
    )
    edges: List[Dict[str, Any]] = Field(
        default_factory=list,
        description=(
            "Cytoscape-compatible edge entries ({'data': {'id': ..., 'source': ..., 'target': ..., 'label': ...}})"
        ),
    )
    payload: Optional[Any] = Field(default=None, description="Optional structured JSON payload")


# ---------------------------------------------------------------------------
# Auditable Neo4j Graph Entities for Per-User Chat History
# ---------------------------------------------------------------------------


class AgentSessionNode(AuditableNode):
    """Per-user conversation session stored in Neo4j with auditable soft-delete support."""

    __label__: ClassVar[str] = "AgentSession"

    user_id: str = Field(..., description="Owning GoSmart Account :User deterministic ID")
    session_key: str = Field(
        default_factory=lambda: str(uuid.uuid4()),
        description="Stable per-session key used for deterministic ID derivation",
    )
    title: str = Field(default="New Session", description="Short display title in the left History panel")
    mode: DisplayMode = Field(default="auto", description="Last active workspace display mode")

    def get_identity_subset(self) -> Dict[str, Any]:
        subset: Dict[str, Any] = {
            "entity": self.__label__,
            "user_id": self.user_id,
            "session_key": self.session_key,
        }
        if self.test_id:
            subset["test_id"] = self.test_id
        return subset


class AgentMessageNode(AuditableNode):
    """Single user or assistant turn belonging to an AgentSession."""

    __label__: ClassVar[str] = "AgentMessage"

    session_id: str = Field(..., description="Parent :AgentSession deterministic ID")
    user_id: str = Field(..., description="Owning :User deterministic ID (enforces strict per-user isolation)")
    sequence: int = Field(..., ge=1, description="Monotonic 1-based turn index within the session")
    role: Literal["user", "assistant"] = Field(..., description="Message speaker role")
    content: str = Field(..., description="Message text content")
    model: Optional[str] = Field(default=None, description="Inference model used (for assistant messages)")
    provider: Optional[str] = Field(default=None, description="Inference provider used (for assistant messages)")
    mode: DisplayMode = Field(default="auto", description="Resolved display mode for this turn")
    blocks_json: str = Field(default="[]", description="JSON-serialized list of DisplayBlock payloads")
    tool_calls_json: str = Field(default="[]", description="JSON-serialized list of MCPToolCallTrace payloads")
    friction_signals_json: str = Field(default="[]", description="JSON-serialized list of FrictionSignal payloads")

    def get_identity_subset(self) -> Dict[str, Any]:
        subset: Dict[str, Any] = {
            "entity": self.__label__,
            "session_id": self.session_id,
            "sequence": self.sequence,
            "role": self.role,
        }
        if self.test_id:
            subset["test_id"] = self.test_id
        return subset


class HasAgentSessionRelation(AuditableRelation):
    """Relationship connecting (:User)-[:HAS_AGENT_SESSION]->(:AgentSession)."""

    __type__: ClassVar[str] = "HAS_AGENT_SESSION"


class HasMessageRelation(AuditableRelation):
    """Relationship connecting (:AgentSession)-[:HAS_MESSAGE]->(:AgentMessage)."""

    __type__: ClassVar[str] = "HAS_MESSAGE"


class AgentFeedbackNode(AuditableNode):
    """Auditable user feedback / MCP frustration report attached to an AgentMessage."""

    __label__: ClassVar[str] = "AgentFeedback"

    message_id: str = Field(..., description="Target :AgentMessage deterministic ID")
    session_id: str = Field(..., description="Owning :AgentSession deterministic ID")
    user_id: str = Field(..., description="Reporting :User deterministic ID")
    rating: FeedbackRating = Field(..., description="User rating: 'up' or 'down'")
    category: FeedbackCategory = Field(default="other", description="Structured MCP feedback category")
    note: Optional[str] = Field(default=None, max_length=1000, description="Optional short operator note")
    provider: Optional[str] = Field(default=None, description="Inference provider active during the turn")
    model: Optional[str] = Field(default=None, description="Inference model active during the turn")

    def get_identity_subset(self) -> Dict[str, Any]:
        subset: Dict[str, Any] = {
            "entity": self.__label__,
            "user_id": self.user_id,
            "message_id": self.message_id,
        }
        if self.test_id:
            subset["test_id"] = self.test_id
        return subset


class HasFeedbackRelation(AuditableRelation):
    """Relationship connecting (:AgentMessage)-[:HAS_FEEDBACK]->(:AgentFeedback)."""

    __type__: ClassVar[str] = "HAS_FEEDBACK"


# ---------------------------------------------------------------------------
# REST API Schemas for Chat & Per-User Session History
# ---------------------------------------------------------------------------


class ChatMessageOut(BaseModel):
    """Serialized conversation message returned to the workspace UI."""

    id: str
    session_id: str
    sequence: int
    role: Literal["user", "assistant"]
    content: str
    model: Optional[str] = None
    provider: Optional[str] = None
    mode: DisplayMode = "auto"
    blocks: List[DisplayBlock] = Field(default_factory=list)
    tool_calls: List[MCPToolCallTrace] = Field(default_factory=list)
    friction_signals: List[FrictionSignal] = Field(default_factory=list)
    created_at: Optional[str] = None


class SessionSummary(BaseModel):
    """Compact session entry shown in the left History panel."""

    id: str
    title: str
    mode: DisplayMode = "auto"
    message_count: int = 0
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class SessionDetail(SessionSummary):
    """Full per-user session including ordered message history."""

    messages: List[ChatMessageOut] = Field(default_factory=list)


class SessionCreateRequest(BaseModel):
    """Payload to start a new named or default chat session."""

    title: Optional[str] = Field(default=None, max_length=120)
    mode: DisplayMode = Field(default="auto")


class SessionClearResponse(BaseModel):
    """Response returned when soft-deleting one or all of the current user's sessions."""

    cleared_sessions: int
    cleared_messages: int = 0
    soft_deleted: bool = True


class ChatTurnRequest(BaseModel):
    """Payload submitted from the bottom chat composer or REST API."""

    message: str = Field(..., min_length=1, max_length=8000, description="User prompt")
    session_id: Optional[str] = Field(default=None, description="Existing session ID; creates a new session if omitted")
    mode: DisplayMode = Field(default="auto", description="Requested top-pane display mode")
    enabled_servers: Optional[List[str]] = Field(
        default=None,
        description="Optional allowlist of MCP server names for this turn (None uses all enabled servers)",
    )


class ChatTurnResponse(BaseModel):
    """Structured response returned after executing an agent turn."""

    session_id: str
    session_title: str
    user_message: ChatMessageOut
    assistant_message: ChatMessageOut
    reply: str
    model: str
    provider: str
    mode: DisplayMode = "auto"
    blocks: List[DisplayBlock] = Field(default_factory=list)
    tool_calls: List[MCPToolCallTrace] = Field(default_factory=list)
    friction_signals: List[FrictionSignal] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


class FeedbackCreateRequest(BaseModel):
    """Payload to record explicit user satisfaction or MCP frustration on an assistant turn."""

    rating: FeedbackRating = Field(..., description="'up' (helpful) or 'down' (MCP issue / frustration)")
    category: FeedbackCategory = Field(
        default="other",
        description="Structured category for analyzing MCP interface gaps",
    )
    note: Optional[str] = Field(default=None, max_length=1000, description="Optional short operator note")


class FeedbackResponse(BaseModel):
    """Persisted auditable feedback record returned after submission."""

    id: str
    message_id: str
    session_id: str
    rating: FeedbackRating
    category: FeedbackCategory
    note: Optional[str] = None
    created_at: Optional[str] = None


__all__ = [
    "DisplayMode",
    "DisplayBlockType",
    "FrictionSignalType",
    "FeedbackRating",
    "FeedbackCategory",
    "FrictionSignal",
    "DisplayBlock",
    "AgentSessionNode",
    "AgentMessageNode",
    "AgentFeedbackNode",
    "HasAgentSessionRelation",
    "HasMessageRelation",
    "HasFeedbackRelation",
    "ChatMessageOut",
    "SessionSummary",
    "SessionDetail",
    "SessionCreateRequest",
    "SessionClearResponse",
    "ChatTurnRequest",
    "ChatTurnResponse",
    "FeedbackCreateRequest",
    "FeedbackResponse",
]
