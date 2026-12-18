"""FastAPI authentication dependencies supporting X-API-Key, Bearer JWT, and HttpOnly session cookies."""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from gosmart_graphite_agent.core.config import get_settings
from gosmart_graphite_agent.core.logging import bind_log_context, get_logger
from gosmart_graphite_agent.core.security import decode_token
from gosmart_graphite_agent.service.user_service import user_service

logger = get_logger("gosmart_agent.auth_dep")
bearer_scheme = HTTPBearer(auto_error=False)


async def _authenticate_jwt_token(raw_token: str, *, auth_type: str) -> Dict[str, Any]:
    try:
        payload = decode_token(raw_token)
    except Exception as exc:
        logger.warning("jwt_validation_failed", auth_type=auth_type, error=str(exc))
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    if payload.get("token_type") != "access":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Provided token is not an access token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user_id = payload.get("sub")
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload: missing 'sub'",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = await user_service.get_user_by_id(str(user_id))
    if not user or not user.get("is_active", True):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User account is inactive or no longer exists",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user["token_claims"] = payload
    return user


async def get_current_user(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
) -> Dict[str, Any]:
    """Extract and validate the authenticated GoSmart Account user from API Key, Bearer JWT, or session cookie."""
    settings = get_settings()
    raw_bearer: Optional[str] = None
    if credentials and credentials.credentials:
        raw_bearer = credentials.credentials.strip()

    # 1. API Key authentication (X-API-Key header or Bearer gs_live_...)
    api_key = x_api_key.strip() if isinstance(x_api_key, str) and x_api_key.strip() else None
    if not api_key and raw_bearer and raw_bearer.startswith(settings.API_KEY_PREFIX):
        api_key = raw_bearer

    if api_key:
        user = await user_service.authenticate_api_key(api_key)
        if not user:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid, revoked, or expired API Key",
                headers={"WWW-Authenticate": "Bearer"},
            )
        request.state.current_user = user
        request.state.raw_jwt = None
        bind_log_context(user_id=user["id"], auth_type="api_key")
        return user

    # 2. JWT Bearer token authentication
    if raw_bearer:
        user = await _authenticate_jwt_token(raw_bearer, auth_type="jwt_bearer")
        request.state.current_user = user
        request.state.raw_jwt = raw_bearer
        bind_log_context(user_id=user["id"], user_email=user.get("primary_email"), auth_type="jwt")
        return user

    # 3. HttpOnly browser session cookie authentication
    cookie_token = request.cookies.get(settings.SESSION_COOKIE_NAME)
    if cookie_token and cookie_token.strip():
        clean_cookie = cookie_token.strip()
        user = await _authenticate_jwt_token(clean_cookie, auth_type="session_cookie")
        request.state.current_user = user
        request.state.raw_jwt = clean_cookie
        bind_log_context(user_id=user["id"], user_email=user.get("primary_email"), auth_type="cookie")
        return user

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication credentials were not provided",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_optional_user(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
) -> Optional[Dict[str, Any]]:
    """Optionally extract the authenticated user if valid credentials are provided."""
    try:
        return await get_current_user(request=request, credentials=credentials, x_api_key=x_api_key)
    except HTTPException:
        return None


__all__ = [
    "bearer_scheme",
    "get_current_user",
    "get_optional_user",
]
