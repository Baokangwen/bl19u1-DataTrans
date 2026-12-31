from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend.models.schemas import TaskRecord, TaskStatus, TransferErrorItem, VerifyMode


class AuditDatabase:
    """线程安全的 SQLite 审计与任务持久化存储。"""

    def __init__(self, db_path: str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS transfer_tasks (
                    task_id TEXT PRIMARY KEY,
                    username TEXT NOT NULL,
                    proposal_code TEXT NOT NULL,
                    disk_id TEXT NOT NULL,
                    disk_label TEXT NOT NULL,
                    target_path TEXT NOT NULL,
                    source_paths_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    verify_mode TEXT NOT NULL,
                    incremental INTEGER NOT NULL DEFAULT 1,
                    bwlimit_mbps INTEGER NOT NULL,
                    total_bytes INTEGER NOT NULL DEFAULT 0,
                    copied_bytes INTEGER NOT NULL DEFAULT 0,
                    total_files INTEGER NOT NULL DEFAULT 0,
                    copied_files INTEGER NOT NULL DEFAULT 0,
                    speed_mbps REAL NOT NULL DEFAULT 0,
                    progress_percent REAL NOT NULL DEFAULT 0,
                    eta_seconds INTEGER,
                    current_file TEXT DEFAULT '',
                    verify_passed INTEGER,
                    report_path TEXT,
                    error_message TEXT,
                    failed_folder TEXT,
                    failed_file TEXT,
                    error_items_json TEXT DEFAULT '[]',
                    note TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT
                );

                CREATE TABLE IF NOT EXISTS audit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    username TEXT NOT NULL,
                    action TEXT NOT NULL,
                    detail_json TEXT NOT NULL
                );
                """
            )
            # 兼容已有旧版 SQLite 数据库的平滑列迁移
            existing_cols = {
                row["name"] for row in conn.execute("PRAGMA table_info(transfer_tasks)").fetchall()
            }
            for col_name, col_def in (
                ("failed_folder", "TEXT"),
                ("failed_file", "TEXT"),
                ("error_items_json", "TEXT DEFAULT '[]'"),
            ):
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE transfer_tasks ADD COLUMN {col_name} {col_def}")

    def upsert_task(self, task: TaskRecord) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO transfer_tasks (
                    task_id, username, proposal_code, disk_id, disk_label, target_path,
                    source_paths_json, status, verify_mode, incremental, bwlimit_mbps,
                    total_bytes, copied_bytes, total_files, copied_files, speed_mbps,
                    progress_percent, eta_seconds, current_file, verify_passed,
                    report_path, error_message, failed_folder, failed_file, error_items_json,
                    note, created_at, started_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    status=excluded.status,
                    bwlimit_mbps=excluded.bwlimit_mbps,
                    total_bytes=excluded.total_bytes,
                    copied_bytes=excluded.copied_bytes,
                    total_files=excluded.total_files,
                    copied_files=excluded.copied_files,
                    speed_mbps=excluded.speed_mbps,
                    progress_percent=excluded.progress_percent,
                    eta_seconds=excluded.eta_seconds,
                    current_file=excluded.current_file,
                    verify_passed=excluded.verify_passed,
                    report_path=excluded.report_path,
                    error_message=excluded.error_message,
                    failed_folder=excluded.failed_folder,
                    failed_file=excluded.failed_file,
                    error_items_json=excluded.error_items_json,
                    started_at=excluded.started_at,
                    finished_at=excluded.finished_at
                """,
                (
                    task.task_id,
                    task.username,
                    task.proposal_code,
                    task.disk_id,
                    task.disk_label,
                    task.target_path,
                    json.dumps(task.source_paths, ensure_ascii=False),
                    task.status.value,
                    task.verify_mode.value,
                    1 if task.incremental else 0,
                    task.bwlimit_mbps,
                    task.total_bytes,
                    task.copied_bytes,
                    task.total_files,
                    task.copied_files,
                    task.speed_mbps,
                    task.progress_percent,
                    task.eta_seconds,
                    task.current_file,
                    None if task.verify_passed is None else (1 if task.verify_passed else 0),
                    task.report_path,
                    task.error_message,
                    task.failed_folder,
                    task.failed_file,
                    json.dumps([e.model_dump() for e in task.error_items], ensure_ascii=False),
                    task.note,
                    task.created_at,
                    task.started_at,
                    task.finished_at,
                ),
            )

    def _row_to_task(self, row: sqlite3.Row) -> TaskRecord:
        raw_err_items = row["error_items_json"] if "error_items_json" in row.keys() else "[]"
        err_items = [TransferErrorItem(**item) for item in json.loads(raw_err_items or "[]")]
        return TaskRecord(
            task_id=row["task_id"],
            username=row["username"],
            proposal_code=row["proposal_code"],
            disk_id=row["disk_id"],
            disk_label=row["disk_label"],
            target_path=row["target_path"],
            source_paths=json.loads(row["source_paths_json"]),
            status=TaskStatus(row["status"]),
            verify_mode=VerifyMode(row["verify_mode"]),
            incremental=bool(row["incremental"]),
            bwlimit_mbps=row["bwlimit_mbps"],
            total_bytes=row["total_bytes"],
            copied_bytes=row["copied_bytes"],
            total_files=row["total_files"],
            copied_files=row["copied_files"],
            speed_mbps=row["speed_mbps"],
            progress_percent=row["progress_percent"],
            eta_seconds=row["eta_seconds"],
            current_file=row["current_file"] or "",
            verify_passed=None if row["verify_passed"] is None else bool(row["verify_passed"]),
            report_path=row["report_path"],
            error_message=row["error_message"],
            failed_folder=row["failed_folder"] if "failed_folder" in row.keys() else None,
            failed_file=row["failed_file"] if "failed_file" in row.keys() else None,
            error_items=err_items,
            note=row["note"] or "",
            created_at=row["created_at"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
        )

    def get_task(self, task_id: str) -> Optional[TaskRecord]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM transfer_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            return self._row_to_task(row) if row else None

    def list_tasks(self, username: Optional[str] = None, limit: int = 100) -> List[TaskRecord]:
        with self._lock, self._connect() as conn:
            if username:
                rows = conn.execute(
                    "SELECT * FROM transfer_tasks WHERE username = ? ORDER BY created_at DESC LIMIT ?",
                    (username, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM transfer_tasks ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [self._row_to_task(r) for r in rows]

    def log_event(self, username: str, action: str, detail: Dict[str, Any]) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO audit_events (created_at, username, action, detail_json) VALUES (?, ?, ?, ?)",
                (datetime.now().isoformat(timespec="seconds"), username, action, json.dumps(detail, ensure_ascii=False)),
            )

    def list_events(self, limit: int = 100) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, created_at, username, action, detail_json FROM audit_events ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [
                {
                    "id": r["id"],
                    "created_at": r["created_at"],
                    "username": r["username"],
                    "action": r["action"],
                    "detail": json.loads(r["detail_json"]),
                }
                for r in rows
            ]
