from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, status

from backend.api.deps import AppContainer, get_container, get_current_user
from backend.models.schemas import LoginRequest, LoginResponse, UserInfo

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login", response_model=LoginResponse)
def login(payload: LoginRequest, container: AppContainer = Depends(get_container)) -> LoginResponse:
    user = container.auth_adapter.authenticate(payload.username, payload.password)
    if not user:
        container.audit_db.log_event(payload.username, "login_failed", {"reason": "invalid_credentials"})
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="LLDAP 账号或密码错误，请核对后重试。",
        )

    token = container.session_store.create(user)
    container.audit_db.log_event(
        user.username,
        "login_success",
        {"role": user.role.value, "groups": user.groups},
    )
    return LoginResponse(
        token=token,
        user=user,
        beamline_name=container.settings.beamline_name,
        app_mode=container.settings.app_mode,
    )


@router.post("/logout")
def logout(
    authorization: Optional[str] = Header(default=None),
    user: UserInfo = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict:
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
        container.session_store.delete(token)
    container.audit_db.log_event(user.username, "logout", {})
    return {"ok": True, "message": "已安全退出登录"}


@router.get("/me", response_model=UserInfo)
def me(user: UserInfo = Depends(get_current_user)) -> UserInfo:
    return user
