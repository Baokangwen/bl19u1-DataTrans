from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from fastapi import Depends, Header, HTTPException, Query, Request, status

from backend.adapters.auth_lldap import LLDAPAuthAdapter
from backend.adapters.ispyb_client import ISPyBAdapter
from backend.adapters.usb_manager import UsbDiskManager
from backend.config import Settings
from backend.db.audit_db import AuditDatabase
from backend.models.schemas import UserInfo, UserRole
from backend.services.task_manager import SessionStore, TaskManager


@dataclass
class AppContainer:
    settings: Settings
    audit_db: AuditDatabase
    auth_adapter: LLDAPAuthAdapter
    ispyb_adapter: ISPyBAdapter
    usb_manager: UsbDiskManager
    session_store: SessionStore
    task_manager: TaskManager


def get_container(request: Request) -> AppContainer:
    return request.app.state.container


def get_current_user(
    authorization: Optional[str] = Header(default=None),
    token_query: Optional[str] = Query(default=None, alias="token"),
    container: AppContainer = Depends(get_container),
) -> UserInfo:
    raw_token: Optional[str] = None
    if authorization and authorization.lower().startswith("bearer "):
        raw_token = authorization.split(" ", 1)[1].strip()
    elif token_query:
        raw_token = token_query.strip()

    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="未登录或会话已过期，请使用 LLDAP 账号登录。",
        )
    user = container.session_store.get(raw_token)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="会话已失效，请重新登录。",
        )
    return user


def require_admin(user: UserInfo = Depends(get_current_user)) -> UserInfo:
    if user.role != UserRole.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="需要线站管理员权限。",
        )
    return user
