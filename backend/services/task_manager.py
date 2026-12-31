from __future__ import annotations

import asyncio
import logging
import secrets
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from backend.adapters.usb_manager import UsbDiskManager
from backend.config import Settings
from backend.db.audit_db import AuditDatabase
from backend.models.schemas import (
    AutoSyncRecord,
    AutoSyncStatus,
    CreateAutoSyncRequest,
    CreateTaskRequest,
    TaskRecord,
    TaskStatus,
    ThrottleStatusResponse,
    UserInfo,
)
from backend.services.path_guard import sanitize_rel_subdir, scan_sources_metadata
from backend.services.transfer_base import TransferBackend, TransferProgress
from backend.services.usb_rsync_backend import UsbRsyncBackend

logger = logging.getLogger(__name__)


class SessionStore:
    """轻量级内存会话管理（配合 LLDAP 登录使用，支持超时自动登出）。"""

    def __init__(self, expire_minutes: int = 120) -> None:
        self._expire_minutes = expire_minutes
        self._lock = threading.Lock()
        self._sessions: Dict[str, Tuple[UserInfo, datetime]] = {}

    def create(self, user: UserInfo) -> str:
        token = secrets.token_urlsafe(32)
        expires = datetime.now() + timedelta(minutes=self._expire_minutes)
        with self._lock:
            self._sessions[token] = (user, expires)
        return token

    def get(self, token: str) -> Optional[UserInfo]:
        with self._lock:
            entry = self._sessions.get(token)
            if not entry:
                return None
            user, expires = entry
            if datetime.now() > expires:
                del self._sessions[token]
                return None
            # 滑动续期
            self._sessions[token] = (user, datetime.now() + timedelta(minutes=self._expire_minutes))
            return user

    def delete(self, token: str) -> None:
        with self._lock:
            self._sessions.pop(token, None)


class TaskManager:
    """
    任务调度与带宽管理器：
    - 同一物理移动硬盘强制串行执行（避免机械盘磁头寻道掉速 & 保护单机 NFS）
    - 支持管理员动态切换全局 NFS 保护限速档位
    - 通过 asyncio.Queue 向 WebSocket 客户端实时推送任务状态与进度
    """

    THROTTLE_PRESETS: Dict[str, int] = {
        "collecting_safe": 60,   # 采数保护模式（默认 60 MB/s，不影响 Pilatus 6M 写盘）
        "standard": 100,         # 标准模式（100 MB/s）
        "maintenance_fast": 200, # 非采数/维护高速模式（200 MB/s）
    }

    def __init__(
        self,
        settings: Settings,
        audit_db: AuditDatabase,
        usb_manager: UsbDiskManager,
        backend: Optional[TransferBackend] = None,
    ) -> None:
        self.settings = settings
        self.audit_db = audit_db
        self.usb_manager = usb_manager
        self.backend: TransferBackend = backend or UsbRsyncBackend()

        self._bwlimit_mbps = settings.default_bwlimit_mbps
        self._throttle_profile = self._match_preset_name(self._bwlimit_mbps)

        self._lock = threading.Lock()
        self._disk_locks: Dict[str, threading.Lock] = {}
        self._cancel_flags: Dict[str, threading.Event] = {}
        self._active_tasks: Dict[str, TaskRecord] = {}
        self._sync_jobs: Dict[str, AutoSyncRecord] = {}
        self._sync_stop_events: Dict[str, threading.Event] = {}
        self._sync_wake_events: Dict[str, threading.Event] = {}
        self._executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="datatrans-worker")

        # WebSocket 实时广播监听队列
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._subscribers: Set[asyncio.Queue] = set()

    def bind_event_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=100)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)

    def _broadcast_event(self, payload: Dict) -> None:
        if not self._loop or not self._subscribers:
            return

        def _push() -> None:
            for q in list(self._subscribers):
                try:
                    if q.full():
                        q.get_nowait()
                    q.put_nowait(payload)
                except Exception:
                    continue

        self._loop.call_soon_threadsafe(_push)

    def _broadcast_task(self, task: TaskRecord) -> None:
        self._broadcast_event({"type": "task_update", "task": task.model_dump()})

    def _broadcast_sync(self, sync: AutoSyncRecord) -> None:
        self._broadcast_event({"type": "sync_update", "sync": sync.model_dump()})

    def get_throttle_status(self) -> ThrottleStatusResponse:
        return ThrottleStatusResponse(
            bwlimit_mbps=self._bwlimit_mbps,
            profile_name=self._throttle_profile,
            presets=dict(self.THROTTLE_PRESETS),
        )

    def set_throttle(self, bwlimit_mbps: int, profile_name: str, operator: str) -> ThrottleStatusResponse:
        with self._lock:
            self._bwlimit_mbps = bwlimit_mbps
            self._throttle_profile = profile_name or self._match_preset_name(bwlimit_mbps)
        self.audit_db.log_event(
            operator,
            "update_throttle",
            {"bwlimit_mbps": self._bwlimit_mbps, "profile_name": self._throttle_profile},
        )
        return self.get_throttle_status()

    def has_active_task_for_disk(self, disk_id: str) -> bool:
        return self.get_disk_active_owner(disk_id) is not None

    def get_disk_active_owner(self, disk_id: str) -> Optional[str]:
        """返回当前正在占用该物理硬盘（普通拷贝或自动同步运行中）的用户名，空闲则返回 None。"""
        with self._lock:
            for t in self._active_tasks.values():
                if t.disk_id == disk_id and t.status in (TaskStatus.QUEUED, TaskStatus.RUNNING, TaskStatus.VERIFYING):
                    return t.username
            for s in self._sync_jobs.values():
                if s.disk_id == disk_id and s.status in (
                    AutoSyncStatus.WATCHING,
                    AutoSyncStatus.SYNCING,
                    AutoSyncStatus.FINALIZING,
                ):
                    return s.username
        return None

    def get_effective_bwlimit_mbps(self) -> int:
        """按全局总带宽上限平分给当前活跃的拷贝/同步任务，防止多组同时拷贝打满单机 NFS。"""
        with self._lock:
            active_disks = {
                t.disk_id
                for t in self._active_tasks.values()
                if t.status in (TaskStatus.QUEUED, TaskStatus.RUNNING, TaskStatus.VERIFYING)
            }
            for s in self._sync_jobs.values():
                if s.status in (AutoSyncStatus.SYNCING, AutoSyncStatus.FINALIZING):
                    active_disks.add(s.disk_id)
            divisor = max(1, len(active_disks))
            return max(10, self._bwlimit_mbps // divisor)

    def active_counts(self) -> Tuple[int, int]:
        with self._lock:
            running = sum(1 for t in self._active_tasks.values() if t.status in (TaskStatus.RUNNING, TaskStatus.VERIFYING))
            queued = sum(1 for t in self._active_tasks.values() if t.status == TaskStatus.QUEUED)
            return running, queued

    def submit_task(
        self,
        user: UserInfo,
        req: CreateTaskRequest,
        validated_sources: List[Path],
    ) -> TaskRecord:
        disk = self.usb_manager.get_disk(req.disk_id)
        if not disk:
            raise ValueError("所选移动硬盘不存在或已被拔出。")
        if not disk.is_writable:
            raise ValueError("所选移动硬盘为只读状态，无法写入。")

        active_owner = self.get_disk_active_owner(req.disk_id)
        if active_owner and active_owner != user.username:
            raise ValueError("该移动硬盘正被其他拷贝任务占用，请确认选择的是您自己的移动硬盘。")

        total_bytes, total_files, _, _ = scan_sources_metadata(validated_sources)
        if total_files == 0:
            raise ValueError("所选源路径下没有可拷贝的文件。")

        # 构建硬盘目标目录:
        # - target_subdir == "." 或 "/" : 明确拷贝到移动硬盘根目录
        # - target_subdir 非空          : 拷贝到用户选定/新建的子目录
        # - target_subdir 为空          : 默认自动按 <线站>_<课题>_<日期> 建目录
        raw_sub = (req.target_subdir or "").strip()
        if raw_sub in (".", "/"):
            target_dir = Path(disk.mount_point)
        else:
            date_tag = datetime.now().strftime("%Y%m%d")
            default_folder = f"{self.settings.beamline_name}_{req.proposal_code or user.username}_{date_tag}"
            custom_sub = sanitize_rel_subdir(raw_sub)
            target_dir = Path(disk.mount_point) / (custom_sub if custom_sub else default_folder)

        task_id = f"DT-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"
        task = TaskRecord(
            task_id=task_id,
            username=user.username,
            proposal_code=req.proposal_code or (user.proposals[0] if user.proposals else user.username),
            disk_id=disk.disk_id,
            disk_label=disk.label,
            target_path=str(target_dir),
            source_paths=[str(p) for p in validated_sources],
            status=TaskStatus.QUEUED,
            verify_mode=req.verify_mode,
            incremental=req.incremental,
            bwlimit_mbps=self._bwlimit_mbps,
            total_bytes=total_bytes,
            total_files=total_files,
            note=req.note,
            created_at=datetime.now().isoformat(timespec="seconds"),
        )

        with self._lock:
            self._active_tasks[task_id] = task
            self._cancel_flags[task_id] = threading.Event()
            if disk.disk_id not in self._disk_locks:
                self._disk_locks[disk.disk_id] = threading.Lock()

        self.audit_db.upsert_task(task)
        self.audit_db.log_event(
            user.username,
            "create_task",
            {
                "task_id": task_id,
                "disk_label": disk.label,
                "total_bytes": total_bytes,
                "total_files": total_files,
                "target_path": str(target_dir),
            },
        )
        self._broadcast_task(task)

        self._executor.submit(self._run_task_worker, task_id, validated_sources, target_dir)
        return task

    def cancel_task(self, task_id: str, operator: str) -> Optional[TaskRecord]:
        with self._lock:
            flag = self._cancel_flags.get(task_id)
            task = self._active_tasks.get(task_id)
        if flag:
            flag.set()
        if task and task.status == TaskStatus.QUEUED:
            task.status = TaskStatus.CANCELLED
            task.finished_at = datetime.now().isoformat(timespec="seconds")
            task.error_message = "任务在排队期间被取消"
            self.audit_db.upsert_task(task)
            self._broadcast_task(task)
        self.audit_db.log_event(operator, "cancel_task", {"task_id": task_id})
        return self.get_task(task_id)

    def get_task(self, task_id: str) -> Optional[TaskRecord]:
        with self._lock:
            if task_id in self._active_tasks:
                return self._active_tasks[task_id].model_copy(deep=True)
        return self.audit_db.get_task(task_id)

    def list_tasks(self, username: Optional[str] = None, limit: int = 100) -> List[TaskRecord]:
        db_tasks = self.audit_db.list_tasks(username=username, limit=limit)
        with self._lock:
            live_map = {k: v.model_copy(deep=True) for k, v in self._active_tasks.items()}
        merged: List[TaskRecord] = []
        for t in db_tasks:
            merged.append(live_map.get(t.task_id, t))
        return merged

    def _run_task_worker(self, task_id: str, sources: List[Path], target_dir: Path) -> None:
        with self._lock:
            task = self._active_tasks.get(task_id)
            cancel_event = self._cancel_flags.get(task_id)
            if not task or not cancel_event:
                return
            disk_lock = self._disk_locks[task.disk_id]

        # 同一物理硬盘严格串行（防止机械盘磁头抖动与 NFS 过载）
        with disk_lock:
            if cancel_event.is_set() or task.status == TaskStatus.CANCELLED:
                task.status = TaskStatus.CANCELLED
                task.finished_at = datetime.now().isoformat(timespec="seconds")
                self.audit_db.upsert_task(task)
                self._broadcast_task(task)
                return

            task.status = TaskStatus.RUNNING
            task.bwlimit_mbps = self.get_effective_bwlimit_mbps()
            task.started_at = datetime.now().isoformat(timespec="seconds")
            self.audit_db.upsert_task(task)
            self._broadcast_task(task)

            def on_progress(p: TransferProgress) -> None:
                task.copied_bytes = p.copied_bytes
                task.total_bytes = p.total_bytes
                task.copied_files = p.copied_files
                task.total_files = p.total_files
                task.speed_mbps = p.speed_mbps
                task.progress_percent = p.progress_percent
                task.eta_seconds = p.eta_seconds
                task.current_file = p.current_file
                if p.progress_percent >= 100.0:
                    task.status = TaskStatus.VERIFYING
                self._broadcast_task(task)

            try:
                result = self.backend.execute(
                    task=task,
                    source_paths=sources,
                    target_dir=target_dir,
                    on_progress=on_progress,
                    is_cancelled=cancel_event.is_set,
                )
            except Exception as exc:
                logger.exception("Task %s crashed", task_id)
                result = None
                task.status = TaskStatus.FAILED
                task.error_message = f"任务执行异常: {exc}"

            if result is not None:
                task.copied_bytes = result.copied_bytes
                task.copied_files = result.copied_files
                task.verify_passed = result.verify_passed
                task.report_path = result.report_path
                task.failed_folder = result.failed_folder
                task.failed_file = result.failed_file
                task.error_items = result.error_items
                if cancel_event.is_set():
                    task.status = TaskStatus.CANCELLED
                    task.error_message = result.error_message or "用户已取消"
                elif result.success:
                    task.status = TaskStatus.COMPLETED
                    task.progress_percent = 100.0
                    task.eta_seconds = 0
                    task.current_file = "全部完成并校验通过"
                else:
                    task.status = TaskStatus.FAILED
                    task.error_message = result.error_message or "未知拷贝错误"

            task.finished_at = datetime.now().isoformat(timespec="seconds")
            self.audit_db.upsert_task(task)
            self.audit_db.log_event(
                task.username,
                f"task_{task.status.value}",
                {
                    "task_id": task.task_id,
                    "copied_files": task.copied_files,
                    "copied_bytes": task.copied_bytes,
                    "verify_passed": task.verify_passed,
                    "failed_folder": task.failed_folder,
                    "failed_file": task.failed_file,
                    "error_count": len(task.error_items),
                    "error": task.error_message,
                },
            )
            self._broadcast_task(task)

    # ------------------------------------------------------------------
    # 全自动「边采边拷」（定时增量同步守护）
    # ------------------------------------------------------------------
    def _resolve_target_dir(self, disk_mount: str, proposal: str, raw_subdir: str) -> Path:
        raw_sub = (raw_subdir or "").strip()
        if raw_sub in (".", "/"):
            return Path(disk_mount)
        date_tag = datetime.now().strftime("%Y%m%d")
        default_folder = f"{self.settings.beamline_name}_{proposal}_{date_tag}"
        custom_sub = sanitize_rel_subdir(raw_sub)
        return Path(disk_mount) / (custom_sub if custom_sub else default_folder)

    def start_auto_sync(
        self,
        user: UserInfo,
        req: CreateAutoSyncRequest,
        validated_sources: List[Path],
    ) -> AutoSyncRecord:
        disk = self.usb_manager.get_disk(req.disk_id)
        if not disk:
            raise ValueError("所选移动硬盘不存在或已被拔出。")
        if not disk.is_writable:
            raise ValueError("所选移动硬盘为只读状态，无法开启自动同步。")

        active_owner = self.get_disk_active_owner(req.disk_id)
        if active_owner:
            if active_owner != user.username:
                raise ValueError("该移动硬盘正被其他用户的拷贝任务占用，请选择您自己的移动硬盘。")
            raise ValueError("该移动硬盘已有正在进行的拷贝或自动同步任务，请先等待完成或停止后再开启。")

        proposal = req.proposal_code or (user.proposals[0] if user.proposals else user.username)
        target_dir = self._resolve_target_dir(disk.mount_point, proposal, req.target_subdir)
        sync_id = f"SYNC-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:5].upper()}"

        record = AutoSyncRecord(
            sync_id=sync_id,
            username=user.username,
            proposal_code=proposal,
            disk_id=disk.disk_id,
            disk_label=disk.label,
            target_path=str(target_dir),
            source_paths=[str(p) for p in validated_sources],
            status=AutoSyncStatus.SYNCING,
            interval_seconds=req.interval_seconds,
            created_at=datetime.now().isoformat(timespec="seconds"),
        )

        stop_evt = threading.Event()
        wake_evt = threading.Event()
        with self._lock:
            self._sync_jobs[sync_id] = record
            self._sync_stop_events[sync_id] = stop_evt
            self._sync_wake_events[sync_id] = wake_evt
            if disk.disk_id not in self._disk_locks:
                self._disk_locks[disk.disk_id] = threading.Lock()

        self.audit_db.log_event(
            user.username,
            "start_auto_sync",
            {
                "sync_id": sync_id,
                "disk_label": disk.label,
                "target_path": str(target_dir),
                "interval_seconds": req.interval_seconds,
            },
        )
        self._broadcast_sync(record)

        worker = threading.Thread(
            target=self._auto_sync_loop,
            args=(sync_id, validated_sources, target_dir),
            daemon=True,
            name=f"autosync-{sync_id}",
        )
        worker.start()
        return record.model_copy(deep=True)

    def trigger_sync_now(self, sync_id: str) -> Optional[AutoSyncRecord]:
        with self._lock:
            wake = self._sync_wake_events.get(sync_id)
            rec = self._sync_jobs.get(sync_id)
        if wake:
            wake.set()
        return rec.model_copy(deep=True) if rec else None

    def stop_auto_sync(self, sync_id: str, operator: str) -> Optional[AutoSyncRecord]:
        with self._lock:
            stop_evt = self._sync_stop_events.get(sync_id)
            wake_evt = self._sync_wake_events.get(sync_id)
            rec = self._sync_jobs.get(sync_id)
        if not rec:
            return None
        if stop_evt:
            stop_evt.set()
        if wake_evt:
            wake_evt.set()
        self.audit_db.log_event(operator, "request_stop_auto_sync", {"sync_id": sync_id})
        return rec.model_copy(deep=True)

    def get_auto_sync(self, sync_id: str) -> Optional[AutoSyncRecord]:
        with self._lock:
            rec = self._sync_jobs.get(sync_id)
            return rec.model_copy(deep=True) if rec else None

    def list_auto_syncs(self, username: Optional[str] = None) -> List[AutoSyncRecord]:
        with self._lock:
            items = [
                r.model_copy(deep=True)
                for r in self._sync_jobs.values()
                if username is None or r.username == username
            ]
        items.sort(key=lambda r: r.created_at, reverse=True)
        return items

    def _auto_sync_loop(self, sync_id: str, sources: List[Path], target_dir: Path) -> None:
        with self._lock:
            rec = self._sync_jobs.get(sync_id)
            stop_evt = self._sync_stop_events.get(sync_id)
            wake_evt = self._sync_wake_events.get(sync_id)
            if not rec or not stop_evt or not wake_evt:
                return
            disk_lock = self._disk_locks[rec.disk_id]

        assert isinstance(self.backend, UsbRsyncBackend)

        while True:
            is_final = stop_evt.is_set()
            rec.status = AutoSyncStatus.FINALIZING if is_final else AutoSyncStatus.SYNCING
            self._broadcast_sync(rec)

            with disk_lock:
                # 运行中跳过 3 秒内刚写入的未落盘文件；最终停止补齐时不再跳过，全量收尾
                skip_sec = 0.0 if is_final else 3.0
                bw = self.get_effective_bwlimit_mbps()
                ok, total_b, total_f, new_f, skipped_w, err, err_items = self.backend.sync_incremental_pass(
                    source_paths=sources,
                    target_dir=target_dir,
                    bwlimit_mbps=bw,
                    skip_recent_seconds=skip_sec,
                    is_cancelled=lambda: False,
                )

            if err_items:
                rec.error_items = (rec.error_items + err_items)[-20:]
                rec.failed_folder = err_items[0].folder
                rec.failed_file = err_items[0].file

            if not ok:
                rec.status = AutoSyncStatus.FAILED
                rec.error_message = err or "自动同步出现异常"
                rec.finished_at = datetime.now().isoformat(timespec="seconds")
                self._broadcast_sync(rec)
                self.audit_db.log_event(
                    rec.username,
                    "auto_sync_failed",
                    {
                        "sync_id": sync_id,
                        "failed_folder": rec.failed_folder,
                        "failed_file": rec.failed_file,
                        "error": rec.error_message,
                    },
                )
                return

            src_total_b, src_total_f, _, _ = scan_sources_metadata(sources)
            rec.sync_rounds += 1
            rec.synced_bytes = total_b
            rec.synced_files = total_f
            rec.source_total_bytes = src_total_b
            rec.source_total_files = src_total_f
            rec.last_new_files = new_f
            rec.skipped_writing_files = skipped_w
            rec.is_up_to_date = (skipped_w == 0 and total_f >= src_total_f and total_b >= src_total_b)
            rec.idle_rounds = (rec.idle_rounds + 1) if (new_f == 0 and rec.is_up_to_date) else 0
            rec.last_sync_at = datetime.now().strftime("%H:%M:%S")

            if is_final:
                v_ok, report_p, v_detail = self.backend.finalize_sync_report(
                    sync_id=sync_id,
                    username=rec.username,
                    proposal_code=rec.proposal_code,
                    source_paths=sources,
                    target_dir=target_dir,
                    total_bytes=total_b,
                    total_files=total_f,
                    rounds=rec.sync_rounds,
                )
                rec.finished_at = datetime.now().isoformat(timespec="seconds")
                if v_ok:
                    rec.status = AutoSyncStatus.COMPLETED
                    rec.report_path = str(report_p) if report_p else None
                else:
                    rec.status = AutoSyncStatus.FAILED
                    rec.error_message = v_detail
                self._broadcast_sync(rec)
                self.audit_db.log_event(
                    rec.username,
                    f"auto_sync_{rec.status.value}",
                    {
                        "sync_id": sync_id,
                        "rounds": rec.sync_rounds,
                        "synced_files": rec.synced_files,
                        "synced_bytes": rec.synced_bytes,
                    },
                )
                return

            rec.status = AutoSyncStatus.WATCHING
            self._broadcast_sync(rec)

            # 等待下一轮间隔，或被「立即同步一次」/「停止并最终补齐」立刻唤醒
            wake_evt.clear()
            wake_evt.wait(timeout=rec.interval_seconds)

    def _match_preset_name(self, mbps: int) -> str:
        for name, val in self.THROTTLE_PRESETS.items():
            if val == mbps:
                return name
        return "custom"
