from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class UserRole(str, Enum):
    USER = "user"
    ADMIN = "admin"


class UserInfo(BaseModel):
    username: str
    display_name: str
    email: Optional[str] = None
    groups: List[str] = Field(default_factory=list)
    role: UserRole = UserRole.USER
    proposals: List[str] = Field(default_factory=list)


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=128)
    password: str = Field(..., min_length=1, max_length=256)


class LoginResponse(BaseModel):
    token: str
    user: UserInfo
    beamline_name: str
    app_mode: str


class AutoProcSummary(BaseModel):
    program: str
    status: str  # SUCCESS | FAILED | RUNNING
    resolution_high: Optional[float] = None
    space_group: Optional[str] = None
    completeness: Optional[float] = None
    output_directory: Optional[str] = None
    size_bytes: int = 0
    file_count: int = 0


class DataCollectionItem(BaseModel):
    collection_id: int
    session_id: int
    proposal_code: str
    sample_name: str
    prefix: str
    image_directory: str
    file_template: str
    number_of_images: int
    start_time: str
    detector: str = "Pilatus 6M"
    wavelength: Optional[float] = None
    size_bytes: int = 0
    file_count: int = 0
    exists_on_disk: bool = True
    is_collecting: bool = False
    auto_procs: List[AutoProcSummary] = Field(default_factory=list)


class BeamlineSession(BaseModel):
    session_id: int
    proposal_code: str
    beamline_name: str
    start_date: str
    end_date: str
    title: str = ""
    root_directories: List[str] = Field(default_factory=list)
    collection_count: int = 0
    total_size_bytes: int = 0


class FileNode(BaseModel):
    name: str
    path: str
    is_dir: bool
    size_bytes: int = 0
    file_count: int = 0
    modified_at: Optional[str] = None
    category: str = "other"  # raw | processed | other


class DirectoryBrowseResponse(BaseModel):
    current_path: str
    parent_path: Optional[str] = None
    allowed_roots: List[str] = Field(default_factory=list)
    entries: List[FileNode] = Field(default_factory=list)
    total_entries: int = 0
    truncated: bool = False


class UsbDiskInfo(BaseModel):
    disk_id: str
    device: str
    label: str
    mount_point: str
    filesystem: str
    total_bytes: int
    free_bytes: int
    used_bytes: int
    is_writable: bool
    is_removable: bool = True
    is_mock: bool = False
    busy: bool = False
    busy_by_other: bool = False
    busy_message: Optional[str] = None
    warnings: List[str] = Field(default_factory=list)


class UsbFolderEntry(BaseModel):
    name: str
    subpath: str
    modified_at: Optional[str] = None


class UsbBrowseResponse(BaseModel):
    disk_id: str
    disk_label: str
    current_subpath: str  # "" 表示硬盘根目录
    parent_subpath: Optional[str] = None
    full_path: str
    is_writable: bool
    folders: List[UsbFolderEntry] = Field(default_factory=list)


class UsbMkdirRequest(BaseModel):
    parent_subpath: str = ""
    folder_name: str = Field(..., min_length=1, max_length=120)


class DownloadTicketRequest(BaseModel):
    source_paths: List[str] = Field(..., min_length=1)


class DownloadTicketResponse(BaseModel):
    ticket: str
    filename: str
    total_bytes: int
    total_files: int
    download_url: str


class PreflightCheckRequest(BaseModel):
    disk_id: str
    source_paths: List[str] = Field(..., min_length=1)
    target_subdir: str = ""


class PreflightCheckResult(BaseModel):
    passed: bool
    disk: UsbDiskInfo
    total_bytes: int
    total_files: int
    max_single_file_bytes: int
    required_bytes_with_margin: int
    errors: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    invalid_filename_samples: List[str] = Field(default_factory=list)


class VerifyMode(str, Enum):
    QUICK = "quick"
    HASH = "hash"


class TaskStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    VERIFYING = "verifying"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class AutoSyncStatus(str, Enum):
    WATCHING = "watching"      # 等待下一轮定时同步
    SYNCING = "syncing"        # 正在执行增量同步
    FINALIZING = "finalizing"  # 正在做停止前最终补齐与校验
    COMPLETED = "completed"    # 已安全停止并校验完成
    FAILED = "failed"


class TransferErrorItem(BaseModel):
    folder: str
    file: str = ""
    reason: str
    detail: str = ""
    fatal: bool = False
    occurred_at: str = ""


class CreateAutoSyncRequest(BaseModel):
    disk_id: str
    proposal_code: str = "general"
    target_subdir: str = ""
    source_paths: List[str] = Field(..., min_length=1)
    interval_seconds: int = Field(default=30, ge=5, le=600)


class AutoSyncRecord(BaseModel):
    sync_id: str
    username: str
    proposal_code: str
    disk_id: str
    disk_label: str
    target_path: str
    source_paths: List[str]
    status: AutoSyncStatus
    interval_seconds: int = 30
    sync_rounds: int = 0
    synced_files: int = 0
    synced_bytes: int = 0
    source_total_files: int = 0
    source_total_bytes: int = 0
    is_up_to_date: bool = False
    idle_rounds: int = 0
    last_new_files: int = 0
    skipped_writing_files: int = 0
    last_sync_at: Optional[str] = None
    report_path: Optional[str] = None
    error_message: Optional[str] = None
    failed_folder: Optional[str] = None
    failed_file: Optional[str] = None
    error_items: List[TransferErrorItem] = Field(default_factory=list)
    created_at: str
    finished_at: Optional[str] = None


class CreateTaskRequest(BaseModel):
    disk_id: str
    proposal_code: str = "general"
    target_subdir: str = ""
    source_paths: List[str] = Field(..., min_length=1)
    verify_mode: VerifyMode = VerifyMode.QUICK
    incremental: bool = True
    note: str = ""


class TaskRecord(BaseModel):
    task_id: str
    username: str
    proposal_code: str
    disk_id: str
    disk_label: str
    target_path: str
    source_paths: List[str]
    status: TaskStatus
    verify_mode: VerifyMode
    incremental: bool = True
    bwlimit_mbps: int
    total_bytes: int = 0
    copied_bytes: int = 0
    total_files: int = 0
    copied_files: int = 0
    speed_mbps: float = 0.0
    progress_percent: float = 0.0
    eta_seconds: Optional[int] = None
    current_file: str = ""
    verify_passed: Optional[bool] = None
    report_path: Optional[str] = None
    error_message: Optional[str] = None
    failed_folder: Optional[str] = None
    failed_file: Optional[str] = None
    error_items: List[TransferErrorItem] = Field(default_factory=list)
    note: str = ""
    created_at: str
    started_at: Optional[str] = None
    finished_at: Optional[str] = None


class ThrottleConfigRequest(BaseModel):
    bwlimit_mbps: int = Field(..., ge=10, le=1000)
    profile_name: str = "custom"


class ThrottleStatusResponse(BaseModel):
    bwlimit_mbps: int
    profile_name: str
    presets: Dict[str, int]


class SystemStatusResponse(BaseModel):
    beamline_name: str
    app_mode: str
    ispyb_mode: str
    data_root: str
    bwlimit_mbps: int
    throttle_profile: str
    active_tasks: int
    queued_tasks: int
    server_time: str
    extra: Dict[str, Any] = Field(default_factory=dict)
