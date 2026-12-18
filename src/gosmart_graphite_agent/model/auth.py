"""GoSmart Account graph models matching gosmart-graphite's Neo4j schema plus Auth API schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Any, ClassVar, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator

from gosmart_graphite_agent.model.auditable import AuditableNode, AuditableRelation


class UserNode(AuditableNode):
    """Graph node representing a GoSmart Account principal (compatible with gosmart-graphite)."""

    __label__: ClassVar[str] = "User"

    display_name: str = Field(..., description="Full display name (e.g. 'System Administrator')")
    primary_email: str = Field(..., description="Canonical primary email address")
    is_active: bool = Field(default=True, description="Whether the user account is active")
    is_shadow: bool = Field(
        default=False,
        description="Whether this is a shadow account provisioned via federated OAuth without local password",
    )
    system_roles: List[str] = Field(
        default_factory=lambda: ["USER"],
        description="Global system roles (e.g. ['USER'], ['PLATFORM_ADMIN'])",
    )
    avatar_url: Optional[str] = Field(default=None, description="Optional avatar image URL")

    @field_validator("primary_email", mode="before")
    @classmethod
    def normalize_email(cls, v: str) -> str:
        return v.strip().lower() if isinstance(v, str) else v

    def get_identity_subset(self) -> Dict[str, Any]:
        subset: Dict[str, Any] = {
            "entity": self.__label__,
            "primary_email": self.primary_email.lower().strip(),
        }
        if self.test_id:
            subset["test_id"] = self.test_id
        return subset


class IdentityNode(AuditableNode):
    """Graph node representing a local or external identity provider claim (gosmart-graphite schema)."""

    __label__: ClassVar[str] = "Identity"

    provider: str = Field(..., description="Identity provider: 'local', 'google', 'github', 'saml_sso'")
    external_sub: str = Field(..., description="Unique provider subject/user identifier")
    identifier: str = Field(..., description="User login identifier or username")
    email: Optional[str] = Field(default=None, description="Provider-reported email address")
    email_verified: bool = Field(default=False, description="Whether the provider has verified the email")
    profile_metadata: Optional[str] = Field(default=None, description="JSON serialized provider claims")

    @field_validator("provider", mode="before")
    @classmethod
    def normalize_provider(cls, v: str) -> str:
        return v.strip().lower() if isinstance(v, str) else v

    def get_identity_subset(self) -> Dict[str, Any]:
        subset: Dict[str, Any] = {
            "entity": self.__label__,
            "provider": self.provider.lower().strip(),
            "external_sub": self.external_sub.strip(),
        }
        if self.test_id:
            subset["test_id"] = self.test_id
        return subset


class AuthenticatorNode(AuditableNode):
    """Graph node representing a credential factor (password, api_key, passkey, totp)."""

    __label__: ClassVar[str] = "Authenticator"

    authenticator_type: str = Field(..., description="Authenticator type: 'password', 'api_key', 'passkey', 'totp'")
    secret_hash: str = Field(..., description="Argon2id hash for password or SHA-256 hash for API key")
    prefix: Optional[str] = Field(default=None, description="Visible key prefix (e.g. 'gs_live_a1b2c3d4')")
    name: Optional[str] = Field(default=None, description="Human-readable credential label")
    scopes: List[str] = Field(default_factory=lambda: ["*"], description="Authorized permission scopes")
    expires_at: Optional[datetime] = Field(default=None, description="Optional expiration timestamp")
    last_used_at: Optional[datetime] = Field(default=None, description="Last authentication timestamp")
    is_revoked: bool = Field(default=False, description="Optional soft-revocation flag")

    def get_identity_subset(self) -> Dict[str, Any]:
        subset: Dict[str, Any] = {
            "entity": self.__label__,
            "authenticator_type": self.authenticator_type,
            "secret_hash": self.secret_hash[:32],
        }
        if self.test_id:
            subset["test_id"] = self.test_id
        return subset


class GroupNode(AuditableNode):
    """Graph node representing an organization, hospital, facility, or care team."""

    __label__: ClassVar[str] = "Group"

    name: str = Field(..., description="Organization or facility name")
    code: str = Field(..., description="Unique uppercase alphanumeric slug")
    group_type: str = Field(default="FACILITY", description="HEALTH_SYSTEM | HOSPITAL | FACILITY | DEPARTMENT | SYSTEM")
    is_active: bool = Field(default=True, description="Whether the group is active")
    description: Optional[str] = Field(default=None, description="Detailed description")

    @field_validator("code", mode="before")
    @classmethod
    def normalize_code(cls, v: str) -> str:
        return v.strip().upper() if isinstance(v, str) else v

    def get_identity_subset(self) -> Dict[str, Any]:
        subset: Dict[str, Any] = {
            "entity": self.__label__,
            "code": self.code.upper().strip(),
        }
        if self.test_id:
            subset["test_id"] = self.test_id
        return subset


class HasIdentityRelation(AuditableRelation):
    """Relationship connecting User -> Identity."""

    __type__: ClassVar[str] = "HAS_IDENTITY"


class UsesAuthenticatorRelation(AuditableRelation):
    """Relationship connecting Identity -> Authenticator."""

    __type__: ClassVar[str] = "USES_AUTHENTICATOR"


class HasAuthenticatorRelation(AuditableRelation):
    """Relationship connecting User -> Authenticator."""

    __type__: ClassVar[str] = "HAS_AUTHENTICATOR"


class MemberOfRelation(AuditableRelation):
    """Relationship connecting User -> Group with group-specific roles and status."""

    __type__: ClassVar[str] = "MEMBER_OF"

    roles: List[str] = Field(default_factory=lambda: ["Viewer"], description="Group-specific roles")
    permissions: List[str] = Field(default_factory=list, description="Granular group permissions")
    status: str = Field(default="ACTIVE", description="ACTIVE | INACTIVE | SUSPENDED | PENDING")
    is_primary: bool = Field(default=False, description="Whether this is the user's primary group")


class BelongsToRelation(AuditableRelation):
    """Relationship connecting Child Group -> Parent Group or Root Group -> System."""

    __type__: ClassVar[str] = "BELONGS_TO"


# ---------------------------------------------------------------------------
# REST API Schemas for Authentication & User Profiles
# ---------------------------------------------------------------------------


class LoginRequest(BaseModel):
    """Payload for GoSmart Account username/email + password login."""

    identifier: str = Field(
        ...,
        min_length=1,
        description="GoSmart Account username or primary email address",
    )
    password: str = Field(..., min_length=1, description="Account password")


class GroupMembershipSummary(BaseModel):
    """Summary of an active group affiliation loaded from Graphite Neo4j."""

    group_id: str
    code: Optional[str] = None
    name: Optional[str] = None
    group_type: Optional[str] = None
    roles: List[str] = Field(default_factory=list)
    is_primary: bool = False


class UserProfileResponse(BaseModel):
    """Authenticated GoSmart Account profile returned by /api/v1/auth/me and login."""

    id: str
    email: str
    display_name: str
    is_active: bool = True
    system_roles: List[str] = Field(default_factory=lambda: ["USER"])
    avatar_url: Optional[str] = None
    groups: List[GroupMembershipSummary] = Field(default_factory=list)


class TokenResponse(BaseModel):
    """JWT access token response returned on login."""

    access_token: str
    token_type: str = "bearer"
    expires_in_minutes: int
    user: UserProfileResponse


__all__ = [
    "UserNode",
    "IdentityNode",
    "AuthenticatorNode",
    "GroupNode",
    "HasIdentityRelation",
    "UsesAuthenticatorRelation",
    "HasAuthenticatorRelation",
    "MemberOfRelation",
    "BelongsToRelation",
    "LoginRequest",
    "GroupMembershipSummary",
    "UserProfileResponse",
    "TokenResponse",
]
