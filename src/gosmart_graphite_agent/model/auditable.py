"""Base auditable graph entity models sharing gosmart-graphite's deterministic UUIDv5 namespace."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any, ClassVar, Dict, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

# Shared namespace matching gosmart-graphite so deterministic IDs align across GoSmart Account & Graph entities
DICOM_GRAPH_NAMESPACE: uuid.UUID = uuid.uuid5(uuid.NAMESPACE_DNS, "gosmart.dicom.graph")

ActionType = Literal["CREATE", "UPDATE", "DELETE", "RESTORE"]


def generate_deterministic_id(
    subset: Dict[str, Any],
    namespace: Optional[uuid.UUID] = None,
) -> str:
    """Generate a deterministic UUIDv5 string from a canonically serialized property subset."""
    ns = namespace or DICOM_GRAPH_NAMESPACE
    canonical_json = json.dumps(subset, sort_keys=True, separators=(",", ":"), default=str)
    return str(uuid.uuid5(ns, canonical_json))


def to_negated_relation_type(rel_type: str) -> str:
    """Return the negated relation type prefixed with 'NOT_'."""
    return rel_type if rel_type.startswith("NOT_") else f"NOT_{rel_type}"


class Auditable(BaseModel):
    """Base auditable entity for all property graph nodes and relationships."""

    id: str = Field(default="", description="Deterministically generated UUIDv5 entity identifier")
    test_id: Optional[str] = Field(
        default=None,
        description="Test isolation tag. Non-empty values mark ephemeral test-generated records.",
    )

    @field_validator("test_id", mode="before")
    @classmethod
    def normalize_test_id(cls, v: Any) -> Optional[str]:
        if isinstance(v, str):
            stripped = v.strip()
            return stripped if stripped else None
        return v

    Action: ActionType = Field(default="CREATE", description="Auditable action: CREATE, UPDATE, DELETE, or RESTORE")
    ActedAt: Optional[datetime] = Field(default=None, description="UTC timestamp of the last action")
    ActedBy: str = Field(default="system", description="Principal or actor responsible for the action")
    CreatedAt: Optional[datetime] = Field(default=None, description="UTC creation timestamp")
    UpdatedAt: Optional[datetime] = Field(default=None, description="UTC last update timestamp")
    ExpiresAt: Optional[datetime] = Field(default=None, description="Optional UTC expiration timestamp")

    model_config = {
        "populate_by_name": True,
        "validate_assignment": True,
    }


class AuditableNode(Auditable):
    """Base class for all graph nodes with single static label enforcement."""

    __label__: ClassVar[str] = "Node"

    def get_identity_subset(self) -> Dict[str, Any]:
        """Return the property subset used to derive the deterministic node ID."""
        raise NotImplementedError("Subclasses must define get_identity_subset")

    def compute_id(self) -> str:
        """Compute deterministic UUIDv5 ID from the identity subset."""
        return generate_deterministic_id(self.get_identity_subset())

    @model_validator(mode="after")
    def populate_deterministic_id(self) -> "AuditableNode":
        """Populate deterministic id automatically when omitted."""
        if not self.id:
            try:
                self.id = self.compute_id()
            except NotImplementedError:
                pass
        return self


class AuditableRelation(Auditable):
    """Base class for all graph relationships with single static type enforcement."""

    __type__: ClassVar[str] = "RELATION"

    start_node_id: str = Field(..., description="Deterministic ID of the source node")
    end_node_id: str = Field(..., description="Deterministic ID of the target node")

    def get_identity_subset(self) -> Dict[str, Any]:
        """Return the property subset used to derive the deterministic relationship ID."""
        subset: Dict[str, Any] = {
            "start_node_id": self.start_node_id,
            "type": self.__type__,
            "end_node_id": self.end_node_id,
        }
        if self.test_id:
            subset["test_id"] = self.test_id
        return subset

    def compute_id(self) -> str:
        """Compute deterministic UUIDv5 relationship ID."""
        return generate_deterministic_id(self.get_identity_subset())

    @classmethod
    def to_negated_type(cls) -> str:
        """Return the negated type for this relationship."""
        return to_negated_relation_type(cls.__type__)

    @model_validator(mode="after")
    def populate_deterministic_id(self) -> "AuditableRelation":
        """Populate deterministic id automatically when omitted."""
        if not self.id:
            self.id = self.compute_id()
        return self


__all__ = [
    "DICOM_GRAPH_NAMESPACE",
    "ActionType",
    "generate_deterministic_id",
    "to_negated_relation_type",
    "Auditable",
    "AuditableNode",
    "AuditableRelation",
]
