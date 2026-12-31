from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect

from backend.api.deps import AppContainer, get_container, get_current_user, require_admin
from backend.models.schemas import (
    AutoSyncRecord,
    CreateAutoSyncRequest,
    CreateTaskRequest,
    SystemStatusResponse,
    TaskRecord,
    ThrottleConfigRequest,
    ThrottleStatusResponse,
    UserInfo,
    UserRole,
)
from backend.services.path_guard import PathAccessError, ensure_path_allowed

router = APIRouter(tags=["tasks"])


@router.get("/api/system/status", response_model=SystemStatusResponse)
def system_status(
    _: UserInfo = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> SystemStatusResponse:
    running, queued = container.task_manager.active_counts()
    throttle = container.task_manager.get_throttle_status()
    return SystemStatusResponse(
        beamline_name=container.settings.beamline_name,
        app_mode=container.settings.app_mode,
        ispyb_mode="mock" if container.settings.is_mock else container.settings.ispyb_mode,
        data_root=str(container.settings.effective_data_root),
        bwlimit_mbps=throttle.bwlimit_mbps,
        throttle_profile=throttle.profile_name,
        active_tasks=running,
        queued_tasks=queued,
        server_time=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    )


@router.post("/api/tasks", response_model=TaskRecord)
def create_task(
    payload: CreateTaskRequest,
    user: UserInfo = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> TaskRecord:
    allowed_roots = container.ispyb_adapter.get_allowed_roots_for_user(user)
    validated_paths: List[Path] = []
    for raw_p in payload.source_paths:
        try:
            p = ensure_path_allowed(raw_p, allowed_roots)
        except PathAccessError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if not p.exists():
            raise HTTPException(status_code=404, detail=f"源路径不存在: {raw_p}")
        validated_paths.append(p)

    try:
        return container.task_manager.submit_task(user, payload, validated_paths)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/tasks", response_model=List[TaskRecord])
def list_tasks(
    scope: str = "mine",
    user: UserInfo = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> List[TaskRecord]:
    if scope == "all" and user.role == UserRole.ADMIN:
        return container.task_manager.list_tasks(username=None, limit=100)
    return container.task_manager.list_tasks(username=user.username, limit=100)


@router.get("/api/tasks/{task_id}", response_model=TaskRecord)
def get_task(
    task_id: str,
    user: UserInfo = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> TaskRecord:
    task = container.task_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.username != user.username and user.role != UserRole.ADMIN:
        raise HTTPException(status_code=403, detail="无权查看他人拷贝任务")
    return task


@router.post("/api/tasks/{task_id}/cancel", response_model=TaskRecord)
def cancel_task(
    task_id: str,
    user: UserInfo = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> TaskRecord:
    task = container.task_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.username != user.username and user.role != UserRole.ADMIN:
        raise HTTPException(status_code=403, detail="无权取消他人任务")
    updated = container.task_manager.cancel_task(task_id, operator=user.username)
    assert updated is not None
    return updated


@router.post("/api/sync/start", response_model=AutoSyncRecord)
def start_auto_sync(
    payload: CreateAutoSyncRequest,
    user: UserInfo = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> AutoSyncRecord:
    allowed_roots = container.ispyb_adapter.get_allowed_roots_for_user(user)
    validated_paths: List[Path] = []
    for raw_p in payload.source_paths:
        try:
            p = ensure_path_allowed(raw_p, allowed_roots)
        except PathAccessError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if not p.exists():
            raise HTTPException(status_code=404, detail=f"源路径不存在: {raw_p}")
        validated_paths.append(p)

    try:
        return container.task_manager.start_auto_sync(user, payload, validated_paths)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/sync", response_model=List[AutoSyncRecord])
def list_auto_syncs(
    scope: str = "mine",
    user: UserInfo = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> List[AutoSyncRecord]:
    if scope == "all" and user.role == UserRole.ADMIN:
        return container.task_manager.list_auto_syncs(username=None)
    return container.task_manager.list_auto_syncs(username=user.username)


@router.post("/api/sync/{sync_id}/trigger", response_model=AutoSyncRecord)
def trigger_auto_sync(
    sync_id: str,
    user: UserInfo = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> AutoSyncRecord:
    rec = container.task_manager.get_auto_sync(sync_id)
    if not rec:
        raise HTTPException(status_code=404, detail="同步任务不存在")
    if rec.username != user.username and user.role != UserRole.ADMIN:
        raise HTTPException(status_code=403, detail="无权操作他人的同步任务")
    updated = container.task_manager.trigger_sync_now(sync_id)
    assert updated is not None
    return updated


@router.post("/api/sync/{sync_id}/stop", response_model=AutoSyncRecord)
def stop_auto_sync(
    sync_id: str,
    user: UserInfo = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> AutoSyncRecord:
    rec = container.task_manager.get_auto_sync(sync_id)
    if not rec:
        raise HTTPException(status_code=404, detail="同步任务不存在")
    if rec.username != user.username and user.role != UserRole.ADMIN:
        raise HTTPException(status_code=403, detail="无权停止他人的同步任务")
    updated = container.task_manager.stop_auto_sync(sync_id, operator=user.username)
    assert updated is not None
    return updated


@router.get("/api/admin/throttle", response_model=ThrottleStatusResponse)
def get_throttle(
    _: UserInfo = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> ThrottleStatusResponse:
    return container.task_manager.get_throttle_status()


@router.put("/api/admin/throttle", response_model=ThrottleStatusResponse)
def update_throttle(
    payload: ThrottleConfigRequest,
    admin: UserInfo = Depends(require_admin),
    container: AppContainer = Depends(get_container),
) -> ThrottleStatusResponse:
    return container.task_manager.set_throttle(
        bwlimit_mbps=payload.bwlimit_mbps,
        profile_name=payload.profile_name,
        operator=admin.username,
    )


@router.get("/api/admin/audit", response_model=List[Dict[str, Any]])
def list_audit_events(
    limit: int = 100,
    _: UserInfo = Depends(require_admin),
    container: AppContainer = Depends(get_container),
) -> List[Dict[str, Any]]:
    return container.audit_db.list_events(limit=min(limit, 500))


@router.websocket("/ws/tasks")
async def tasks_websocket(websocket: WebSocket) -> None:
    container: AppContainer = websocket.app.state.container
    token = websocket.query_params.get("token", "")
    user = container.session_store.get(token)
    if not user:
        await websocket.close(code=4401)
        return

    await websocket.accept()
    queue = container.task_manager.subscribe()
    try:
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=20.0)
                ev_type = event.get("type")
                if ev_type == "task_update":
                    owner = event.get("task", {}).get("username")
                elif ev_type == "sync_update":
                    owner = event.get("sync", {}).get("username")
                else:
                    owner = None
                if user.role == UserRole.ADMIN or owner == user.username:
                    await websocket.send_json(event)
            except asyncio.TimeoutError:
                await websocket.send_json({"type": "heartbeat"})
    except WebSocketDisconnect:
        pass
    finally:
        container.task_manager.unsubscribe(queue)
