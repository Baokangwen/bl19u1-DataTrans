from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from backend.api.deps import AppContainer, get_container, get_current_user
from backend.models.schemas import (
    PreflightCheckRequest,
    PreflightCheckResult,
    UsbBrowseResponse,
    UsbDiskInfo,
    UsbFolderEntry,
    UsbMkdirRequest,
    UserInfo,
)
from backend.services.path_guard import (
    WINDOWS_INVALID_CHARS_RE,
    PathAccessError,
    ensure_path_allowed,
    sanitize_rel_subdir,
    scan_sources_metadata,
)

router = APIRouter(prefix="/api/usb", tags=["usb"])

FAT32_MAX_FILE_BYTES = 4 * 1024 * 1024 * 1024 - 1  # 4 GiB - 1


def _annotate_disk_occupancy(disk: UsbDiskInfo, user: UserInfo, container: AppContainer) -> UsbDiskInfo:
    owner = container.task_manager.get_disk_active_owner(disk.disk_id)
    if owner:
        disk.busy = True
        if owner != user.username:
            disk.busy_by_other = True
            disk.busy_message = "该硬盘正被其他拷贝任务占用，请勿误选"
        else:
            disk.busy_by_other = False
            disk.busy_message = "正在向该硬盘拷贝中"
    return disk


@router.get("/disks", response_model=List[UsbDiskInfo])
def list_usb_disks(
    user: UserInfo = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> List[UsbDiskInfo]:
    return [_annotate_disk_occupancy(d, user, container) for d in container.usb_manager.list_disks()]


@router.post("/preflight", response_model=PreflightCheckResult)
def preflight_check(
    payload: PreflightCheckRequest,
    user: UserInfo = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> PreflightCheckResult:
    """
    拷贝前强制自动体检：
      1) 校验源路径白名单权限
      2) 检查移动硬盘是否被他人占用（防串盘）与可写性（拦截脏标记 NTFS / 只读 APFS）
      3) 检查剩余空间（含安全余量）
      4) 检查 FAT32 4GB 单文件限制
      5) 检查 Windows 非法文件名字符
    """
    disk = container.usb_manager.get_disk(payload.disk_id)
    if not disk:
        raise HTTPException(status_code=404, detail="未找到所选移动硬盘，请刷新硬盘列表。")
    disk = _annotate_disk_occupancy(disk, user, container)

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

    total_bytes, total_files, max_single, invalid_samples = scan_sources_metadata(validated_paths)
    margin = container.settings.disk_free_margin_ratio
    required_with_margin = int(total_bytes * (1.0 + margin))

    errors: List[str] = []
    warnings: List[str] = list(disk.warnings)

    if disk.busy_by_other:
        errors.append("该移动硬盘正被其他用户的拷贝任务占用，请确认选择您自己的移动硬盘。")

    if total_files == 0:
        errors.append("所选目录中未发现任何文件。")

    if not disk.is_writable:
        errors.append("目标移动硬盘当前为只读状态，无法写入。请检查硬盘状态或更换 exFAT/NTFS 移动硬盘。")

    if required_with_margin > disk.free_bytes:
        need_gb = required_with_margin / (1024 ** 3)
        free_gb = disk.free_bytes / (1024 ** 3)
        errors.append(
            f"移动硬盘剩余空间不足：需要约 {need_gb:.2f} GB（含 {int(margin * 100)}% 缓冲），当前可用仅 {free_gb:.2f} GB。"
        )

    fs_low = disk.filesystem.lower()
    if fs_low in ("vfat", "fat32", "msdos"):
        if max_single > FAT32_MAX_FILE_BYTES:
            errors.append("检测到超过 4GB 的单个文件，而目标硬盘为 FAT32 格式，无法写入！请更换 exFAT 或 NTFS 硬盘。")
        elif total_files > 10000:
            warnings.append(f"选中包含 {total_files} 个文件，FAT32 写入海量 .cbf 文件速度极慢，强烈建议改用 exFAT/NTFS。")

    if invalid_samples:
        warnings.append(
            f"发现 {len(invalid_samples)} 个包含 Windows 非法字符（:*?\"<>|）的文件或目录，拷贝时将自动替换为下划线 '_'。"
        )

    return PreflightCheckResult(
        passed=len(errors) == 0,
        disk=disk,
        total_bytes=total_bytes,
        total_files=total_files,
        max_single_file_bytes=max_single,
        required_bytes_with_margin=required_with_margin,
        errors=errors,
        warnings=warnings,
        invalid_filename_samples=invalid_samples,
    )


@router.get("/disks/{disk_id}/browse", response_model=UsbBrowseResponse)
def browse_usb_disk(
    disk_id: str,
    subpath: str = Query(default="", description="相对于硬盘挂载点的子目录路径"),
    user: UserInfo = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> UsbBrowseResponse:
    """浏览移动硬盘内的文件夹，便于用户选择目标目录。"""
    disk = container.usb_manager.get_disk(disk_id)
    if not disk:
        raise HTTPException(status_code=404, detail="未找到所选移动硬盘。")
    disk = _annotate_disk_occupancy(disk, user, container)
    if disk.busy_by_other:
        raise HTTPException(status_code=403, detail="该移动硬盘正被其他拷贝任务占用，禁止浏览。")

    mount_root = Path(disk.mount_point).resolve()
    clean_sub = sanitize_rel_subdir(subpath)
    target = (mount_root / clean_sub).resolve() if clean_sub else mount_root

    try:
        target = ensure_path_allowed(str(target), [str(mount_root)])
    except PathAccessError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    if not target.exists() or not target.is_dir():
        raise HTTPException(status_code=404, detail="目标文件夹不存在。")

    parent_subpath: Optional[str] = None
    if target != mount_root:
        rel_parent = target.parent.relative_to(mount_root).as_posix()
        parent_subpath = "" if rel_parent == "." else rel_parent

    folders: List[UsbFolderEntry] = []
    try:
        for child in sorted(target.iterdir(), key=lambda p: p.name.lower()):
            if not child.is_dir():
                continue
            # 过滤系统隐藏卷目录
            if child.name in ("System Volume Information", "$RECYCLE.BIN", ".Trashes", ".Spotlight-V100", "lost+found"):
                continue
            try:
                mtime = datetime.fromtimestamp(child.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
            except OSError:
                mtime = None
            rel = child.relative_to(mount_root).as_posix()
            folders.append(UsbFolderEntry(name=child.name, subpath=rel, modified_at=mtime))
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"读取硬盘目录失败: {exc}") from exc

    cur_rel = "" if target == mount_root else target.relative_to(mount_root).as_posix()
    return UsbBrowseResponse(
        disk_id=disk.disk_id,
        disk_label=disk.label,
        current_subpath=cur_rel,
        parent_subpath=parent_subpath,
        full_path=str(target),
        is_writable=disk.is_writable,
        folders=folders,
    )


@router.post("/disks/{disk_id}/mkdir")
def create_usb_folder(
    disk_id: str,
    payload: UsbMkdirRequest,
    user: UserInfo = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict:
    """在移动硬盘指定目录下新建文件夹。"""
    disk = container.usb_manager.get_disk(disk_id)
    if not disk:
        raise HTTPException(status_code=404, detail="未找到所选移动硬盘。")
    disk = _annotate_disk_occupancy(disk, user, container)
    if disk.busy_by_other:
        raise HTTPException(status_code=403, detail="该移动硬盘正被其他拷贝任务占用，无法新建文件夹。")
    if not disk.is_writable:
        raise HTTPException(status_code=400, detail="该移动硬盘为只读状态，无法新建文件夹。")

    folder_name = payload.folder_name.strip()
    if (
        not folder_name
        or folder_name in (".", "..")
        or "/" in folder_name
        or "\\" in folder_name
        or WINDOWS_INVALID_CHARS_RE.search(folder_name)
    ):
        raise HTTPException(status_code=400, detail='文件夹名称不合法，不能包含 / \\ : * ? " < > | 等特殊字符。')

    mount_root = Path(disk.mount_point).resolve()
    parent_sub = sanitize_rel_subdir(payload.parent_subpath)
    parent_dir = (mount_root / parent_sub).resolve() if parent_sub else mount_root
    try:
        parent_dir = ensure_path_allowed(str(parent_dir), [str(mount_root)])
    except PathAccessError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    if not parent_dir.exists() or not parent_dir.is_dir():
        raise HTTPException(status_code=404, detail="父目录不存在。")

    new_dir = (parent_dir / folder_name).resolve()
    try:
        ensure_path_allowed(str(new_dir), [str(mount_root)])
    except PathAccessError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    if new_dir.exists():
        raise HTTPException(status_code=409, detail=f"文件夹「{folder_name}」已存在。")

    try:
        new_dir.mkdir(parents=False, exist_ok=False)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"创建文件夹失败: {exc}") from exc

    new_rel = new_dir.relative_to(mount_root).as_posix()
    container.audit_db.log_event(
        user.username,
        "usb_mkdir",
        {"disk_label": disk.label, "subpath": new_rel},
    )
    return {"ok": True, "name": folder_name, "subpath": new_rel, "full_path": str(new_dir)}


@router.post("/disks/{disk_id}/eject")
def eject_disk(
    disk_id: str,
    user: UserInfo = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict:
    if container.task_manager.has_active_task_for_disk(disk_id):
        raise HTTPException(status_code=409, detail="该移动硬盘仍有正在进行或排队中的拷贝任务，请等待完成或先取消任务后再弹出。")

    ok, msg = container.usb_manager.eject_disk(disk_id)
    container.audit_db.log_event(user.username, "eject_disk", {"disk_id": disk_id, "ok": ok, "message": msg})
    if not ok:
        raise HTTPException(status_code=500, detail=msg)
    return {"ok": True, "message": msg}


@router.post("/mock/reconnect")
def reconnect_mock_disks(
    _: UserInfo = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> dict:
    if not container.settings.is_mock:
        raise HTTPException(status_code=400, detail="仅 Mock 模式支持重新插入模拟硬盘。")
    container.usb_manager.reset_mock_disks()
    return {"ok": True, "message": "已重新插入模拟移动硬盘"}
