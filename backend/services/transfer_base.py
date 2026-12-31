from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional

from backend.models.schemas import TaskRecord, TransferErrorItem


@dataclass
class TransferProgress:
    copied_bytes: int
    total_bytes: int
    copied_files: int
    total_files: int
    speed_mbps: float
    progress_percent: float
    eta_seconds: Optional[int]
    current_file: str = ""


@dataclass
class TransferResult:
    success: bool
    copied_bytes: int
    copied_files: int
    verify_passed: bool
    report_path: Optional[str] = None
    error_message: Optional[str] = None
    failed_folder: Optional[str] = None
    failed_file: Optional[str] = None
    error_items: List[TransferErrorItem] = field(default_factory=list)


ProgressCallback = Callable[[TransferProgress], None]
CancelCheck = Callable[[], bool]


class TransferBackend(ABC):
    """
    传输后端统一抽象层。
    - 一期：UsbRsyncBackend（控制室本地 USB 移动硬盘拷贝）
    - 二期：HttpArchiveBackend / SftpGatewayBackend / GlobusBackend（远程 Data Portal 下载）
    """

    backend_name: str = "base"

    @abstractmethod
    def execute(
        self,
        task: TaskRecord,
        source_paths: List[Path],
        target_dir: Path,
        on_progress: ProgressCallback,
        is_cancelled: CancelCheck,
    ) -> TransferResult:
        """同步执行拷贝、校验并生成交付清单报告。"""
        raise NotImplementedError
