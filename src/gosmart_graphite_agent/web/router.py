"""Server-rendered HTML routes for GoSmart Account login and the Antigravity-style workspace."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Query, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from gosmart_graphite_agent.core.auth_dependency import get_optional_user
from gosmart_graphite_agent.core.config import get_settings
from gosmart_graphite_agent.core.security import (
    create_access_token,
    generate_csrf_token,
    verify_csrf_token,
)
from gosmart_graphite_agent.service.mcp_registry_service import mcp_registry_service
from gosmart_graphite_agent.service.session_service import session_service
from gosmart_graphite_agent.service.user_service import user_service

WEB_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = WEB_DIR / "templates"
STATIC_DIR = WEB_DIR / "static"

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
web_router = APIRouter(include_in_schema=False)

CSRF_COOKIE_NAME = "gosmart_agent_csrf"


def _wants_html(request: Request) -> bool:
    accept = (request.headers.get("accept") or "").lower()
    return "text/html" in accept


def _safe_next_url(next_url: Optional[str], default: str = "/workspace") -> str:
    if not next_url:
        return default
    candidate = next_url.strip()
    if candidate.startswith("/") and not candidate.startswith("//"):
        return candidate
    return default


def _get_or_create_csrf_token(request: Request) -> str:
    existing = request.cookies.get(CSRF_COOKIE_NAME)
    if existing and len(existing.strip()) >= 16:
        return existing.strip()
    return generate_csrf_token()


def _set_csrf_cookie(response: Response, csrf_token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf_token,
        httponly=False,
        samesite="lax",
        secure=settings.SESSION_COOKIE_SECURE,
        path="/",
    )


def _validate_csrf_or_error(request: Request, csrf_token: str) -> Optional[str]:
    cookie_val = request.cookies.get(CSRF_COOKIE_NAME)
    if not verify_csrf_token(cookie_val, csrf_token):
        return "Security token validation failed. Please reload the page and try again."
    return None


def _render(
    request: Request,
    template_name: str,
    context: Dict[str, Any],
    *,
    current_user: Optional[Dict[str, Any]] = None,
    status_code: int = status.HTTP_200_OK,
) -> Response:
    settings = get_settings()
    csrf_token = _get_or_create_csrf_token(request)
    merged: Dict[str, Any] = {
        "app_name": settings.APP_NAME,
        "app_version": settings.APP_VERSION,
        "api_v1_prefix": settings.API_V1_PREFIX,
        "dev_mode": settings.DEV_MODE,
        "inference_provider": settings.INFERENCE_PROVIDER,
        "inference_model": settings.INFERENCE_MODEL,
        "current_user": current_user,
        "csrf_token": csrf_token,
        **context,
    }
    response = templates.TemplateResponse(
        request=request,
        name=template_name,
        context=merged,
        status_code=status_code,
    )
    _set_csrf_cookie(response, csrf_token)
    return response


def _redirect_to_login(next_path: str = "/workspace") -> RedirectResponse:
    return RedirectResponse(
        url=f"/login?next={quote(next_path, safe='/?=&:')}",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@web_router.get("/", response_model=None)
async def root_page(
    request: Request,
    current_user: Optional[Dict[str, Any]] = Depends(get_optional_user),
) -> Response:
    """Redirect browsers to /workspace (or /login); return JSON service metadata to API clients."""
    settings = get_settings()
    if not _wants_html(request):
        return JSONResponse(
            content={
                "name": settings.APP_NAME,
                "version": settings.APP_VERSION,
                "docs_url": "/docs",
                "api_v1": settings.API_V1_PREFIX,
                "inference_provider": settings.INFERENCE_PROVIDER,
                "inference_model": settings.INFERENCE_MODEL,
            }
        )
    if current_user:
        return RedirectResponse(url="/workspace", status_code=status.HTTP_303_SEE_OTHER)
    return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)


@web_router.get("/login", response_class=HTMLResponse)
async def login_page(
    request: Request,
    next: Optional[str] = Query(default=None),
    logged_out: Optional[str] = Query(default=None),
    current_user: Optional[Dict[str, Any]] = Depends(get_optional_user),
) -> Response:
    """Render the GoSmart Account sign-in page."""
    target = _safe_next_url(next, default="/workspace")
    if current_user:
        return RedirectResponse(url=target, status_code=status.HTTP_303_SEE_OTHER)

    notice = "You have been signed out." if logged_out else None
    return _render(
        request,
        "login.html",
        {
            "next_url": target,
            "form_identifier": "",
            "error": None,
            "notice": notice,
        },
    )


@web_router.post("/login", response_class=HTMLResponse)
async def login_submit(
    request: Request,
    identifier: str = Form(default=""),
    password: str = Form(default=""),
    next_url: str = Form(default="/workspace"),
    csrf_token: str = Form(default=""),
) -> Response:
    """Authenticate GoSmart Account username/email + password and set an HttpOnly JWT cookie."""
    target = _safe_next_url(next_url, default="/workspace")
    ctx: Dict[str, Any] = {
        "next_url": target,
        "form_identifier": identifier.strip(),
        "error": None,
        "notice": None,
    }

    csrf_err = _validate_csrf_or_error(request, csrf_token)
    if csrf_err:
        ctx["error"] = csrf_err
        return _render(request, "login.html", ctx, status_code=status.HTTP_403_FORBIDDEN)

    if not identifier.strip() or not password:
        ctx["error"] = "Please enter your GoSmart Account username or email and password."
        return _render(request, "login.html", ctx, status_code=status.HTTP_400_BAD_REQUEST)

    user = await user_service.authenticate_local(identifier=identifier.strip(), password=password)
    if not user:
        ctx["error"] = "Invalid username/email or password."
        return _render(request, "login.html", ctx, status_code=status.HTTP_401_UNAUTHORIZED)

    settings = get_settings()
    access_token = create_access_token(
        {
            "sub": user["id"],
            "email": user.get("primary_email", ""),
            "roles": user.get("system_roles", ["USER"]),
        }
    )
    response = RedirectResponse(url=target, status_code=status.HTTP_303_SEE_OTHER)
    response.set_cookie(
        key=settings.SESSION_COOKIE_NAME,
        value=access_token,
        max_age=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        httponly=True,
        samesite="lax",
        secure=settings.SESSION_COOKIE_SECURE,
        path="/",
    )
    return response


@web_router.post("/logout")
async def logout_submit(
    request: Request,
    csrf_token: str = Form(default=""),
) -> Response:
    """Clear the HttpOnly JWT session cookie and redirect to /login."""
    csrf_err = _validate_csrf_or_error(request, csrf_token)
    if csrf_err:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)

    settings = get_settings()
    response = RedirectResponse(url="/login?logged_out=1", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(key=settings.SESSION_COOKIE_NAME, path="/")
    return response


@web_router.get("/workspace", response_class=HTMLResponse)
@web_router.get("/chat", response_class=HTMLResponse)
async def workspace_page(
    request: Request,
    session_id: Optional[str] = Query(default=None),
    current_user: Optional[Dict[str, Any]] = Depends(get_optional_user),
) -> Response:
    """Render the post-login Antigravity-style MCP Chat & Configuration workspace."""
    if not current_user:
        return _redirect_to_login("/workspace")

    user_id = str(current_user["id"])
    sessions = await session_service.list_sessions(user_id=user_id)
    active_session = None
    if session_id:
        active_session = await session_service.get_session(user_id=user_id, session_id=session_id)
    elif sessions:
        active_session = await session_service.get_session(user_id=user_id, session_id=sessions[0].id)

    mcp_snapshot = mcp_registry_service.get_snapshot()
    settings = get_settings()

    bootstrap_payload = {
        "apiBase": settings.API_V1_PREFIX,
        "user": {
            "id": user_id,
            "email": current_user.get("primary_email", ""),
            "displayName": current_user.get("display_name") or current_user.get("primary_email") or "User",
            "roles": list(current_user.get("system_roles") or ["USER"]),
        },
        "inference": {
            "provider": settings.INFERENCE_PROVIDER,
            "model": settings.INFERENCE_MODEL,
        },
        "sessions": [s.model_dump() for s in sessions],
        "activeSession": active_session.model_dump() if active_session else None,
        "mcp": mcp_snapshot.model_dump(),
    }

    return _render(
        request,
        "workspace.html",
        {
            "bootstrap_json": json.dumps(bootstrap_payload),
            "sessions": sessions,
            "mcp_snapshot": mcp_snapshot,
        },
        current_user=current_user,
    )
