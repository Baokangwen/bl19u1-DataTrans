from __future__ import annotations

import os
import secrets
import tarfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from backend.adapters.ispyb_client import calc_dir_stats
from backend.api.deps import AppContainer, get_container, get_current_user
from backend.models.schemas import (
    BeamlineSession,
    DataCollectionItem,
    DirectoryBrowseResponse,
    DownloadTicketRequest,
    DownloadTicketResponse,
    FileNode,
    UserInfo,
)
from backend.services.path_guard import PathAccessError, ensure_path_allowed, scan_sources_metadata

router = APIRouter(prefix="/api/data", tags=["data"])

# 短期一次性下载票据存储（让浏览器通过原生下载流直接落盘，不占前端内存）
_TICKET_LOCK = threading.Lock()
_DOWNLOAD_TICKETS: Dict[str, Tuple[str, List[Path], str, datetime]] = {}


def _cleanup_expired_tickets() -> None:
    now = datetime.now()
    expired = [k for k, v in _DOWNLOAD_TICKETS.items() if now > v[3]]
    for k in expired:
        _DOWNLOAD_TICKETS.pop(k, None)


def _iter_tar_stream(source_paths: List[Path], get_bwlimit_mbps) -> Iterator[bytes]:
    """
    高性能零临时文件 PAX TAR 流式生成器：
    - 使用 4 线程并行预读队列从 SMB/NFS 提前读取下几帧 .cbf（重叠网络读与 HTTP 发，显著提升 Windows Z: 盘速度）
    - 4MB 大块顺序读取，单文件 <= 16MB 一次性读入内存，大文件流式分块，内存占用始终受控
    - 仅在累计超速 >= 50ms 时才限速休眠，避免 Windows 15.6ms 定时器粒度拖慢吞吐
    """
    large_file_threshold = 16 * 1024 * 1024  # 16 MB 以下（涵盖全部 Pilatus 6M .cbf）整帧并行预读
    chunk_size = 4 * 1024 * 1024  # 4 MB 大块读取
    prefetch_workers = 4
    prefetch_window = 6
    start_ts = time.monotonic()
    bytes_sent = 0

    def maybe_throttle() -> None:
        bw_bps = max(10, get_bwlimit_mbps()) * 1024 * 1024
        elapsed = time.monotonic() - start_ts
        expected = bytes_sent / bw_bps
        if expected - elapsed >= 0.05:
            time.sleep(min(0.2, expected - elapsed))

    def collect_entries() -> Iterator[Tuple[Path, str]]:
        used_top_names: Dict[str, int] = {}
        for src in source_paths:
            if not src.exists():
                continue
            base_name = src.name
            cnt = used_top_names.get(base_name, 0)
            used_top_names[base_name] = cnt + 1
            top_name = base_name if cnt == 0 else f"{base_name}_{cnt}"

            if src.is_file():
                yield src, top_name
            else:
                for root, _, files in os.walk(src):
                    rel_dir = Path(root).relative_to(src)
                    for fname in sorted(files):
                        fpath = Path(root) / fname
                        rel_arc = (Path(top_name) / rel_dir / fname).as_posix()
                        yield fpath, rel_arc

    def prefetch_one(abs_file: Path, arcname: str) -> Optional[Tuple[Path, str, int, int, Optional[bytes]]]:
        try:
            st = abs_file.stat()
            if st.st_size <= large_file_threshold:
                data = abs_file.read_bytes()
                return abs_file, arcname, len(data), int(st.st_mtime), data
            return abs_file, arcname, st.st_size, int(st.st_mtime), None
        except OSError:
            return None

    def emit_prefetched(item: Tuple[Path, str, int, int, Optional[bytes]]) -> Iterator[bytes]:
        nonlocal bytes_sent
        abs_file, arcname, size_b, mtime_i, data = item
        ti = tarfile.TarInfo(name=arcname)
        ti.size = size_b
        ti.mtime = mtime_i
        ti.mode = 0o644
        header_bytes = ti.tobuf(format=tarfile.PAX_FORMAT, encoding="utf-8", errors="surrogateescape")
        yield header_bytes
        bytes_sent += len(header_bytes)

        if data is not None:
            if data:
                yield data
                bytes_sent += len(data)
            maybe_throttle()
        else:
            written = 0
            with open(abs_file, "rb") as fin:
                while written < size_b:
                    buf = fin.read(min(chunk_size, size_b - written))
                    if not buf:
                        break
                    written += len(buf)
                    yield buf
                    bytes_sent += len(buf)
                    maybe_throttle()
            if written < size_b:
                yield b"\x00" * (size_b - written)

        rem = size_b % 512
        if rem:
            yield b"\x00" * (512 - rem)

    entry_iter = collect_entries()
    with ThreadPoolExecutor(max_workers=prefetch_workers, thread_name_prefix="tar-prefetch") as pool:
        queue = deque()
        for _ in range(prefetch_window):
            nxt = next(entry_iter, None)
            if nxt is None:
                break
            queue.append(pool.submit(prefetch_one, nxt[0], nxt[1]))

        while queue:
            fut = queue.popleft()
            nxt = next(entry_iter, None)
            if nxt is not None:
                queue.append(pool.submit(prefetch_one, nxt[0], nxt[1]))
            res = fut.result()
            if res is not None:
                yield from emit_prefetched(res)

    # TAR 结束标记：两个 512 字节全零块
    yield b"\x00" * 1024


@router.get("/sessions", response_model=List[BeamlineSession])
def list_sessions(
    user: UserInfo = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> List[BeamlineSession]:
    return container.ispyb_adapter.get_sessions_for_user(user)


@router.get("/sessions/{session_id}/collections", response_model=List[DataCollectionItem])
def list_collections(
    session_id: int,
    user: UserInfo = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> List[DataCollectionItem]:
    return container.ispyb_adapter.get_collections_for_session(user, session_id)


@router.get("/browse", response_model=DirectoryBrowseResponse)
def browse_directory(
    path: Optional[str] = Query(default=None, description="待浏览目录，留空则返回首个授权根目录"),
    limit: int = Query(default=300, ge=50, le=50000, description="单页最大返回文件数（子文件夹始终全部返回）"),
    user: UserInfo = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> DirectoryBrowseResponse:
    allowed_roots = container.ispyb_adapter.get_allowed_roots_for_user(user)
    if not allowed_roots:
        return DirectoryBrowseResponse(current_path="", parent_path=None, allowed_roots=[], entries=[])

    target_str = path.strip() if path else allowed_roots[0]
    try:
        target = ensure_path_allowed(target_str, allowed_roots)
    except PathAccessError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    if not target.exists() or not target.is_dir():
        raise HTTPException(status_code=404, detail=f"目录不存在: {target}")

    # 计算合法的上一级目录（不得跳出白名单根）
    parent_path: Optional[str] = None
    try:
        ensure_path_allowed(str(target.parent), allowed_roots)
        if target.parent != target:
            parent_path = str(target.parent)
    except PathAccessError:
        parent_path = None

    # 使用 os.scandir()：在 Windows SMB 与 Linux NFS 下直接复用目录项元数据，避免逐文件网络 stat() 与子目录递归 os.walk() 阻塞
    dir_items: List[Tuple[str, str, float]] = []
    file_items: List[Tuple[str, str, int, float]] = []

    try:
        with os.scandir(target) as it:
            for entry in it:
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                    st = entry.stat(follow_symlinks=False)
                    if is_dir:
                        dir_items.append((entry.name, entry.path, st.st_mtime))
                    else:
                        file_items.append((entry.name, entry.path, st.st_size, st.st_mtime))
                except OSError:
                    continue
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"读取目录失败: {exc}") from exc

    # 文件夹按最新修改时间倒序（当天新实验目录置顶）；文件按名称正序（00001.cbf -> 10319.cbf）
    dir_items.sort(key=lambda x: (-x[2], x[0].lower()))
    file_items.sort(key=lambda x: x[0].lower())

    total_entries = len(dir_items) + len(file_items)
    truncated = len(file_items) > limit
    visible_files = file_items[:limit] if truncated else file_items

    entries: List[FileNode] = []
    for name, fpath, mtime_ts in dir_items:
        entries.append(
            FileNode(
                name=name,
                path=fpath,
                is_dir=True,
                size_bytes=-1,
                file_count=-1,
                modified_at=datetime.fromtimestamp(mtime_ts).strftime("%Y-%m-%d %H:%M:%S"),
                category=_classify_dir_name(name),
            )
        )

    for name, fpath, size_b, mtime_ts in visible_files:
        suffix = os.path.splitext(name)[1].lower()
        cat = "raw" if suffix in (".cbf", ".h5", ".img") else "other"
        entries.append(
            FileNode(
                name=name,
                path=fpath,
                is_dir=False,
                size_bytes=size_b,
                file_count=1,
                modified_at=datetime.fromtimestamp(mtime_ts).strftime("%Y-%m-%d %H:%M:%S"),
                category=cat,
            )
        )

    return DirectoryBrowseResponse(
        current_path=str(target),
        parent_path=parent_path,
        allowed_roots=allowed_roots,
        entries=entries,
        total_entries=total_entries,
        truncated=truncated,
    )


def _calc_dir_stats_bounded(path: Path, max_seconds: float = 0.12, max_files: int = 3000) -> Tuple[int, int]:
    """
    NFS 友好的限时目录统计：
    - 常规目录快速返回精确 (bytes, files)
    - 海量 .cbf 大目录（如 /ramdisk 根或数万帧目录）超时即止，返回 (-1, -1)，防止浏览目录时拖慢 NFS。
    """
    deadline = time.monotonic() + max_seconds
    total_bytes = 0
    total_files = 0
    for root, _, files in os.walk(path):
        if time.monotonic() > deadline:
            return -1, -1
        for name in files:
            total_files += 1
            if total_files > max_files or (total_files % 128 == 0 and time.monotonic() > deadline):
                return -1, -1
            try:
                total_bytes += (Path(root) / name).stat().st_size
            except OSError:
                continue
    return total_bytes, total_files


def _classify_dir_name(name: str) -> str:
    low = name.lower()
    if "raw" in low:
        return "raw"
    if any(k in low for k in ("proc", "autoproc", "xia2", "dials", "xds")):
        return "processed"
    return "other"


@router.post("/download-ticket", response_model=DownloadTicketResponse)
def create_download_ticket(
    payload: DownloadTicketRequest,
    user: UserInfo = Depends(get_current_user),
    container: AppContainer = Depends(get_container),
) -> DownloadTicketResponse:
    """校验权限并签发一次性流式 .tar 下载票据（5 分钟内有效）。"""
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

    total_bytes, total_files, _, _ = scan_sources_metadata(validated_paths)
    if total_files == 0:
        raise HTTPException(status_code=400, detail="所选目录中没有任何可下载的文件。")

    date_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
    if len(validated_paths) == 1:
        filename = f"{validated_paths[0].name}_{date_tag}.tar"
    else:
        proposal = (user.proposals[0] if user.proposals else user.username)
        filename = f"{container.settings.beamline_name}_{proposal}_{date_tag}.tar"

    ticket = secrets.token_urlsafe(24)
    expires = datetime.now() + timedelta(minutes=5)
    with _TICKET_LOCK:
        _cleanup_expired_tickets()
        _DOWNLOAD_TICKETS[ticket] = (user.username, validated_paths, filename, expires)

    container.audit_db.log_event(
        user.username,
        "lan_download_start",
        {
            "filename": filename,
            "total_files": total_files,
            "total_bytes": total_bytes,
            "source_paths": [str(p) for p in validated_paths],
        },
    )

    return DownloadTicketResponse(
        ticket=ticket,
        filename=filename,
        total_bytes=total_bytes,
        total_files=total_files,
        download_url=f"/api/data/download/{ticket}",
    )


@router.get("/download/{ticket}")
def stream_download_tar(
    ticket: str,
    container: AppContainer = Depends(get_container),
) -> StreamingResponse:
    """按一次性票据流式返回无压缩 .tar 文件，供局域网浏览器直接落盘保存。"""
    with _TICKET_LOCK:
        _cleanup_expired_tickets()
        entry = _DOWNLOAD_TICKETS.pop(ticket, None)

    if not entry:
        raise HTTPException(status_code=404, detail="下载链接已失效或已使用，请重新点击下载。")

    _, validated_paths, filename, _ = entry
    encoded_name = quote(filename)
    headers = {
        "Content-Disposition": f"attachment; filename=\"data.tar\"; filename*=UTF-8''{encoded_name}",
        "Cache-Control": "no-store",
    }
    return StreamingResponse(
        _iter_tar_stream(validated_paths, container.task_manager.get_effective_bwlimit_mbps),
        media_type="application/x-tar",
        headers=headers,
    )
