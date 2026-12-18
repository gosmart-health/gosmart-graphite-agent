"""REST API endpoints for Genkit MCP chat and strictly per-user auditable session history."""

from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Request, status

from gosmart_graphite_agent.core.auth_dependency import get_current_user
from gosmart_graphite_agent.model.chat import (
    ChatTurnRequest,
    ChatTurnResponse,
    FeedbackCreateRequest,
    FeedbackResponse,
    SessionClearResponse,
    SessionCreateRequest,
    SessionDetail,
    SessionSummary,
)
from gosmart_graphite_agent.service.chat_service import ChatProviderError, chat_service
from gosmart_graphite_agent.service.session_service import session_service

router = APIRouter(tags=["Chat & History"])


@router.get("/sessions", response_model=List[SessionSummary])
async def list_my_sessions(
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> List[SessionSummary]:
    """List active chat sessions belonging exclusively to the authenticated user."""
    return await session_service.list_sessions(user_id=str(current_user["id"]))


@router.post("/sessions", response_model=SessionSummary, status_code=status.HTTP_201_CREATED)
async def create_my_session(
    payload: SessionCreateRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> SessionSummary:
    """Create a new chat session scoped to the authenticated user."""
    acted_by = f"user:{current_user.get('primary_email') or current_user['id']}"
    return await session_service.create_session(
        user_id=str(current_user["id"]),
        title=payload.title,
        mode=payload.mode,
        acted_by=acted_by,
    )


@router.get("/sessions/{session_id}", response_model=SessionDetail)
async def get_my_session(
    session_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> SessionDetail:
    """Retrieve a single chat session and its messages (strictly owned by current user)."""
    detail = await session_service.get_session(user_id=str(current_user["id"]), session_id=session_id)
    if detail is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat session not found.")
    return detail


@router.delete("/sessions/{session_id}", response_model=SessionClearResponse)
async def soft_delete_my_session(
    session_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> SessionClearResponse:
    """Auditable soft-delete (Action='DELETE') of a single session owned by current user."""
    acted_by = f"user:{current_user.get('primary_email') or current_user['id']}"
    res = await session_service.soft_delete_session(
        user_id=str(current_user["id"]),
        session_id=session_id,
        acted_by=acted_by,
    )
    if res.cleared_sessions == 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat session not found.")
    return res


@router.delete("/sessions", response_model=SessionClearResponse)
async def clear_all_my_sessions(
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> SessionClearResponse:
    """Auditable soft-delete (Action='DELETE') of ALL active chat sessions owned by current user."""
    acted_by = f"user:{current_user.get('primary_email') or current_user['id']}"
    return await session_service.clear_user_sessions(
        user_id=str(current_user["id"]),
        acted_by=acted_by,
    )


@router.post("/chat", response_model=ChatTurnResponse)
async def send_chat_turn(
    payload: ChatTurnRequest,
    request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> ChatTurnResponse:
    """Run a Genkit + MCP agent turn and persist the exchange to the user's session history."""
    user_jwt = getattr(request.state, "raw_jwt", None)
    try:
        return await chat_service.chat(payload, user=current_user, user_jwt=user_jwt)
    except ChatProviderError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@router.post("/messages/{message_id}/feedback", response_model=FeedbackResponse, status_code=status.HTTP_201_CREATED)
async def submit_message_feedback(
    message_id: str,
    payload: FeedbackCreateRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
) -> FeedbackResponse:
    """Record auditable user feedback or MCP frustration for an assistant message owned by current user."""
    acted_by = f"user:{current_user.get('primary_email') or current_user['id']}"
    saved = await session_service.record_feedback(
        user_id=str(current_user["id"]),
        message_id=message_id,
        rating=payload.rating,
        category=payload.category,
        note=payload.note,
        acted_by=acted_by,
    )
    if saved is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat message not found.")
    return saved
