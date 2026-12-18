"""REST API endpoints for GoSmart Account login and current-user profile."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException, status

from gosmart_graphite_agent.core.auth_dependency import get_current_user
from gosmart_graphite_agent.core.config import get_settings
from gosmart_graphite_agent.core.security import create_access_token
from gosmart_graphite_agent.model.auth import (
    GroupMembershipSummary,
    LoginRequest,
    TokenResponse,
    UserProfileResponse,
)
from gosmart_graphite_agent.service.user_service import user_service

router = APIRouter(prefix="/auth", tags=["Auth"])


def to_user_profile(user: Dict[str, Any]) -> UserProfileResponse:
    """Convert an authenticated Neo4j User dictionary into a public UserProfileResponse."""
    raw_groups = user.get("groups") or []
    groups = [
        GroupMembershipSummary(
            group_id=str(g.get("group_id", "")),
            code=g.get("code"),
            name=g.get("name"),
            group_type=g.get("group_type"),
            roles=list(g.get("roles") or []),
            is_primary=bool(g.get("is_primary", False)),
        )
        for g in raw_groups
        if isinstance(g, dict) and g.get("group_id")
    ]
    return UserProfileResponse(
        id=str(user["id"]),
        email=str(user.get("primary_email", "")),
        display_name=str(user.get("display_name") or user.get("primary_email") or ""),
        is_active=bool(user.get("is_active", True)),
        system_roles=list(user.get("system_roles") or ["USER"]),
        avatar_url=user.get("avatar_url"),
        groups=groups,
    )


@router.post("/login", response_model=TokenResponse)
async def login(payload: LoginRequest) -> TokenResponse:
    """Authenticate with GoSmart Account username/email and password and return a signed JWT."""
    user = await user_service.authenticate_local(
        identifier=payload.identifier,
        password=payload.password,
    )
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username/email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    settings = get_settings()
    token = create_access_token(
        {
            "sub": user["id"],
            "email": user.get("primary_email", ""),
            "roles": user.get("system_roles", ["USER"]),
        }
    )
    return TokenResponse(
        access_token=token,
        token_type="bearer",
        expires_in_minutes=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES,
        user=to_user_profile(user),
    )


@router.get("/me", response_model=UserProfileResponse)
async def get_me(current_user: Dict[str, Any] = Depends(get_current_user)) -> UserProfileResponse:
    """Return the authenticated GoSmart Account profile."""
    return to_user_profile(current_user)
