from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple

from backend.models.schemas import TaskRecord, TransferErrorItem, VerifyMode
from backend.services.path_guard import WINDOWS_INVALID_CHARS_RE
from backend.services.transfer_base import (
    CancelCheck,
    ProgressCallback,
    TransferBackend,
    TransferProgress,
    TransferResult,
)

logger = logging.getLogger(__name__)

# 解析 rsync --info=progress2 输出，例如: "  1,234,567  45%   62.31MB/s    0:00:12"
RSYNC_PROGRESS_RE = re.compile(
    r"^\s*([\d,]+)\s+(\d+)%\s+([\d.]+)([kMG]?B/s)"
)
# 从 rsync stderr 中提取出错路径（例如: rsync: send_files failed to open "/ramdisk/a/b.cbf": Permission denied (13)）
RSYNC_STDERR_PATH_RE = re.compile(r'"([^"]+)"')


def diagnose_os_error(exc: OSError) -> Tuple[str, bool]:
    """
    将底层操作系统 I/O 异常翻译为易懂的中文原因，并判断是否为必须立即中断的致命错误。
    返回: (中文原因, is_fatal)
    """
    err_no = getattr(exc, "errno", None)
    msg_low = str(exc).lower()

    if err_no == errno.ENOSPC or "no space left" in msg_low or "磁盘空间不足" in msg_low:
        return "目标移动硬盘剩余空间已满，已自动中断拷贝（清理空间或换盘后可继续增量续拷）", True
    if err_no == errno.EROFS or "read-only file system" in msg_low:
        return "目标移动硬盘意外变为只读状态，已自动中断拷贝", True
    if err_no in (errno.EIO, errno.ENODEV, errno.ENXIO, errno.ESTALE) or "input/output error" in msg_low:
        return "移动硬盘连接断开或发生读写 I/O 错误（请检查 USB 接口/供电或硬盘健康状态）", True
    if err_no in (errno.EACCES, errno.EPERM) or "permission denied" in msg_low:
        return "文件无读取权限或目标目录拒绝写入", False
    if err_no == errno.ENOENT or "no such file" in msg_low:
        return "源文件在拷贝过程中已不存在或被移动", False
    if err_no == errno.EFBIG or "file too large" in msg_low:
        return "单个文件体积超出目标硬盘文件系统上限（例如 FAT32 限制 4GB）", True
    return f"文件读写异常: {exc}", False


def diagnose_rsync_error(returncode: int, stderr_text: str, src_path: Path) -> Tuple[str, str, str, bool]:
    """
    解析 rsync 错误码与 stderr，返回: (中文原因, 出错文件夹, 出错文件, is_fatal)
    """
    low = stderr_text.lower()
    failed_folder = str(src_path if src_path.is_dir() else src_path.parent)
    failed_file = ""

    m = RSYNC_STDERR_PATH_RE.search(stderr_text)
    if m:
        extracted = Path(m.group(1))
        failed_file = extracted.name
        if str(extracted.parent) not in (".", ""):
            failed_folder = str(extracted.parent)

    if "no space left" in low or returncode == 11:
        return "目标移动硬盘空间已满，已自动中断拷贝", failed_folder, failed_file, True
    if "read-only file system" in low:
        return "目标移动硬盘变为只读状态，已中断拷贝", failed_folder, failed_file, True
    if "input/output error" in low or returncode in (12, 30, 35):
        return "移动硬盘断连或 NFS/USB I/O 读写超时中断，请检查接口与网络", failed_folder, failed_file, True
    if "permission denied" in low:
        return "部分文件无权限读取或写入", failed_folder, failed_file, False
    if returncode == 23:
        return "部分文件读取或写入失败（已记录出错目录，其余文件可继续或重试）", failed_folder, failed_file, False
    return f"rsync 拷贝出错（错误码 {returncode}）", failed_folder, failed_file, True


class UsbRsyncBackend(TransferBackend):
    """
    现场 USB 移动硬盘传输引擎。
    - Linux 环境下若检测到 rsync：使用针对 Pilatus 6M + NFS 调优的 rsync 参数：
        -rltW --inplace --no-perms --no-owner --no-group --modify-window=2 --bwlimit=<KB/s>
      （禁用 -z 压缩、启用 --whole-file 避免 NFS 二次读、--modify-window=2 兼容 exFAT/FAT32 增量同步）
    - Windows 或无 rsync 环境：自动使用带带宽限速、2秒时间戳增量比对、断点友好覆盖的纯 Python 顺序拷贝引擎。
    """

    backend_name = "usb_rsync"

    def execute(
        self,
        task: TaskRecord,
        source_paths: List[Path],
        target_dir: Path,
        on_progress: ProgressCallback,
        is_cancelled: CancelCheck,
    ) -> TransferResult:
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            reason, is_fatal = diagnose_os_error(exc)
            err_item = TransferErrorItem(
                folder=str(target_dir),
                file="",
                reason=reason,
                detail=str(exc),
                fatal=is_fatal,
                occurred_at=datetime.now().strftime("%H:%M:%S"),
            )
            return TransferResult(
                success=False,
                copied_bytes=0,
                copied_files=0,
                verify_passed=False,
                error_message=reason,
                failed_folder=str(target_dir),
                failed_file="",
                error_items=[err_item],
            )

        use_rsync = platform.system().lower() == "linux" and shutil.which("rsync") is not None

        if use_rsync:
            ok, copied_bytes, copied_files, err, err_items = self._copy_with_rsync(
                task, source_paths, target_dir, on_progress, is_cancelled
            )
        else:
            ok, copied_bytes, copied_files, err, err_items = self._copy_with_python(
                task, source_paths, target_dir, on_progress, is_cancelled
            )

        if not ok:
            first = err_items[0] if err_items else None
            return TransferResult(
                success=False,
                copied_bytes=copied_bytes,
                copied_files=copied_files,
                verify_passed=False,
                error_message=err,
                failed_folder=first.folder if first else None,
                failed_file=first.file if first else None,
                error_items=err_items,
            )

        # 若有单文件非致命报错，明确标示哪些文件夹/文件出错，仍返回清晰诊断
        if err_items:
            first = err_items[0]
            summary = f"共有 {len(err_items)} 个文件拷贝失败（首个出错文件夹：{first.folder}），其余 {copied_files} 个文件已拷完，排查后可点「继续增量续拷」。"
            return TransferResult(
                success=False,
                copied_bytes=copied_bytes,
                copied_files=copied_files,
                verify_passed=False,
                error_message=summary,
                failed_folder=first.folder,
                failed_file=first.file,
                error_items=err_items,
            )

        # 执行完整性校验
        verify_ok, verify_detail = self._verify_transfer(
            source_paths, target_dir, task.verify_mode, is_cancelled
        )
        if not verify_ok:
            return TransferResult(
                success=False,
                copied_bytes=copied_bytes,
                copied_files=copied_files,
                verify_passed=False,
                error_message=verify_detail,
            )

        # 写入随盘交付报告
        report_path = self._write_copy_report(
            task=task,
            source_paths=source_paths,
            target_dir=target_dir,
            copied_bytes=copied_bytes,
            copied_files=copied_files,
            verify_detail=verify_detail,
        )

        return TransferResult(
            success=True,
            copied_bytes=copied_bytes,
            copied_files=copied_files,
            verify_passed=True,
            report_path=str(report_path),
            error_items=[],
        )

    def sync_incremental_pass(
        self,
        source_paths: List[Path],
        target_dir: Path,
        bwlimit_mbps: int,
        skip_recent_seconds: float,
        is_cancelled: CancelCheck,
    ) -> Tuple[bool, int, int, int, int, Optional[str], List[TransferErrorItem]]:
        """
        执行一轮「边采边拷」增量同步：
        - skip_recent_seconds > 0 时，自动跳过刚刚修改（正在被 Pilatus 写入）的未落盘文件。
        - 遇致命错误（硬盘满/断连/只读）立即中断并指出出错文件夹与文件；单文件权限类错误记录明细并继续其余文件。
        返回: (ok, total_target_bytes, total_target_files, new_or_updated_files, skipped_writing_files, error, error_items)
        """
        error_items: List[TransferErrorItem] = []
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            reason, is_fatal = diagnose_os_error(exc)
            error_items.append(
                TransferErrorItem(
                    folder=str(target_dir),
                    file="",
                    reason=reason,
                    detail=str(exc),
                    fatal=is_fatal,
                    occurred_at=datetime.now().strftime("%H:%M:%S"),
                )
            )
            return False, 0, 0, 0, 0, reason, error_items

        now_ts = time.time()
        skipped_writing = 0

        use_rsync = platform.system().lower() == "linux" and shutil.which("rsync") is not None
        if use_rsync:
            bwlimit_kbps = max(1024, int(bwlimit_mbps * 1024))
            new_files_est = 0
            total_b = 0
            total_f = 0

            for src in source_paths:
                if is_cancelled():
                    return False, total_b, total_f, new_files_est, skipped_writing, "同步已中断", error_items
                if not src.exists():
                    continue
                safe_name = WINDOWS_INVALID_CHARS_RE.sub("_", src.name)
                dest = target_dir / safe_name

                exclude_args: List[str] = []
                if skip_recent_seconds > 0 and src.is_dir():
                    for root, _, files in os.walk(src):
                        for fname in files:
                            fp = Path(root) / fname
                            try:
                                if now_ts - fp.stat().st_mtime < skip_recent_seconds:
                                    rel = fp.relative_to(src).as_posix()
                                    exclude_args.extend(["--exclude", f"/{rel}"])
                                    skipped_writing += 1
                            except OSError:
                                continue
                elif skip_recent_seconds > 0 and src.is_file():
                    try:
                        if now_ts - src.stat().st_mtime < skip_recent_seconds:
                            skipped_writing += 1
                            continue
                    except OSError:
                        continue

                before_b, before_f = self._count_path(dest) if dest.exists() else (0, 0)
                cmd = [
                    "rsync",
                    "-rltW",
                    "--inplace",
                    "--no-perms",
                    "--no-owner",
                    "--no-group",
                    "--modify-window=2",
                    f"--bwlimit={bwlimit_kbps}",
                    *exclude_args,
                ]
                if src.is_dir():
                    dest.mkdir(parents=True, exist_ok=True)
                    cmd.extend([str(src) + "/", str(dest) + "/"])
                else:
                    cmd.extend([str(src), str(dest)])

                res = subprocess.run(cmd, capture_output=True, text=True)
                if res.returncode not in (0, 24):
                    reason, f_folder, f_file, is_fatal = diagnose_rsync_error(res.returncode, res.stderr.strip(), src)
                    error_items.append(
                        TransferErrorItem(
                            folder=f_folder,
                            file=f_file,
                            reason=reason,
                            detail=res.stderr.strip()[:500],
                            fatal=is_fatal,
                            occurred_at=datetime.now().strftime("%H:%M:%S"),
                        )
                    )
                    if is_fatal:
                        return False, total_b, total_f, new_files_est, skipped_writing, f"{reason}（出错目录：{f_folder}）", error_items

                after_b, after_f = self._count_path(dest) if dest.exists() else (0, 0)
                total_b += after_b
                total_f += after_f
                new_files_est += max(0, after_f - before_f)

            return True, total_b, total_f, new_files_est, skipped_writing, None, error_items

        # 跨平台 Python 增量同步（支持限速与跳过正在写入的文件）
        bw_bps = max(1, bwlimit_mbps) * 1024 * 1024
        chunk_size = 512 * 1024
        start_mono = time.monotonic()
        written_actual = 0
        new_or_updated = 0
        total_b = 0
        total_f = 0

        for src in source_paths:
            if not src.exists():
                continue
            safe_root = WINDOWS_INVALID_CHARS_RE.sub("_", src.name)
            pairs: List[Tuple[Path, Path]] = []
            if src.is_file():
                pairs.append((src, target_dir / safe_root))
            else:
                for root, _, files in os.walk(src):
                    rel_dir = Path(root).relative_to(src)
                    safe_parts = [WINDOWS_INVALID_CHARS_RE.sub("_", p) for p in rel_dir.parts]
                    dst_dir = target_dir / safe_root
                    if safe_parts:
                        dst_dir = dst_dir.joinpath(*safe_parts)
                    for fname in sorted(files):
                        pairs.append((Path(root) / fname, dst_dir / WINDOWS_INVALID_CHARS_RE.sub("_", fname)))

            for sf, df in pairs:
                if is_cancelled():
                    return False, total_b, total_f, new_or_updated, skipped_writing, "同步已中断", error_items
                try:
                    src_st = sf.stat()
                except OSError:
                    continue

                if skip_recent_seconds > 0 and (now_ts - src_st.st_mtime) < skip_recent_seconds:
                    skipped_writing += 1
                    continue

                need_copy = True
                if df.exists():
                    try:
                        dst_st = df.stat()
                        if dst_st.st_size == src_st.st_size and abs(dst_st.st_mtime - src_st.st_mtime) <= 2.0:
                            need_copy = False
                    except OSError:
                        need_copy = True

                if need_copy:
                    try:
                        df.parent.mkdir(parents=True, exist_ok=True)
                        with open(sf, "rb") as fin, open(df, "wb") as fout:
                            while True:
                                buf = fin.read(chunk_size)
                                if not buf:
                                    break
                                fout.write(buf)
                                written_actual += len(buf)
                                elapsed = time.monotonic() - start_mono
                                expected = written_actual / bw_bps
                                if expected > elapsed:
                                    time.sleep(min(0.15, expected - elapsed))
                        shutil.copystat(sf, df, follow_symlinks=True)
                        new_or_updated += 1
                    except OSError as exc:
                        reason, is_fatal = diagnose_os_error(exc)
                        error_items.append(
                            TransferErrorItem(
                                folder=str(sf.parent),
                                file=sf.name,
                                reason=reason,
                                detail=str(exc),
                                fatal=is_fatal,
                                occurred_at=datetime.now().strftime("%H:%M:%S"),
                            )
                        )
                        if is_fatal:
                            return (
                                False,
                                total_b,
                                total_f,
                                new_or_updated,
                                skipped_writing,
                                f"{reason}（中断位置：{sf.parent} / {sf.name}）",
                                error_items,
                            )
                        continue

                total_f += 1
                total_b += src_st.st_size

        return True, total_b, total_f, new_or_updated, skipped_writing, None, error_items

    def finalize_sync_report(
        self,
        sync_id: str,
        username: str,
        proposal_code: str,
        source_paths: List[Path],
        target_dir: Path,
        total_bytes: int,
        total_files: int,
        rounds: int,
    ) -> Tuple[bool, Optional[Path], str]:
        """自动同步停止时执行最终数量/大小校验并生成随盘交付报告。"""
        ok, detail = self._verify_transfer(source_paths, target_dir, VerifyMode.QUICK, lambda: False)
        if not ok:
            return False, None, detail

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        report_data = {
            "sync_id": sync_id,
            "mode": "auto_sync",
            "username": username,
            "proposal_code": proposal_code,
            "completed_at": now_str,
            "sync_rounds": rounds,
            "target_path": str(target_dir),
            "source_paths": [str(p) for p in source_paths],
            "copied_files": total_files,
            "copied_bytes": total_bytes,
            "verify_result": detail,
        }
        json_path = target_dir / f"SYNC_REPORT_{sync_id}.json"
        txt_path = target_dir / f"SYNC_REPORT_{sync_id}.txt"
        json_path.write_text(json.dumps(report_data, ensure_ascii=False, indent=2), encoding="utf-8")
        txt_path.write_text(
            "\n".join(
                [
                    "============================================================",
                    "  MX Beamline DataTrans — 边采边拷（自动同步）交付报告",
                    "============================================================",
                    f"同步编号   : {sync_id}",
                    f"用户账号   : {username}",
                    f"课题编号   : {proposal_code}",
                    f"结束时间   : {now_str}",
                    f"同步轮次   : 共 {rounds} 轮增量同步",
                    f"文件总数   : {total_files}",
                    f"总数据量   : {total_bytes:,} 字节 ({total_bytes / (1024 * 1024):.2f} MB)",
                    f"校验结论   : {detail}",
                    "============================================================",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        return True, txt_path, detail

    def _copy_with_rsync(
        self,
        task: TaskRecord,
        source_paths: List[Path],
        target_dir: Path,
        on_progress: ProgressCallback,
        is_cancelled: CancelCheck,
    ) -> Tuple[bool, int, int, Optional[str], List[TransferErrorItem]]:
        bwlimit_kbps = max(1024, int(task.bwlimit_mbps * 1024))
        total_bytes = max(task.total_bytes, 1)
        total_files = task.total_files
        accumulated_bytes = 0
        accumulated_files = 0
        error_items: List[TransferErrorItem] = []

        for src in source_paths:
            if is_cancelled():
                return False, accumulated_bytes, accumulated_files, "用户已取消拷贝任务", error_items

            # 保留最后一级目录/文件名，并在目标盘做安全路径映射
            safe_name = WINDOWS_INVALID_CHARS_RE.sub("_", src.name)
            dest = target_dir / safe_name

            cmd = [
                "rsync",
                "-rltW",
                "--inplace",
                "--no-perms",
                "--no-owner",
                "--no-group",
                "--modify-window=2",
                f"--bwlimit={bwlimit_kbps}",
                "--info=progress2",
                "--no-inc-recursive",
            ]
            if not task.incremental:
                cmd.append("--ignore-times")

            if src.is_dir():
                dest.mkdir(parents=True, exist_ok=True)
                cmd.extend([str(src) + "/", str(dest) + "/"])
            else:
                cmd.extend([str(src), str(dest)])

            logger.info("Running rsync: %s", " ".join(cmd))
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )

            src_bytes_done = 0
            try:
                assert proc.stdout is not None
                for raw_line in proc.stdout:
                    if is_cancelled():
                        proc.terminate()
                        proc.wait(timeout=5)
                        return False, accumulated_bytes + src_bytes_done, accumulated_files, "用户已取消拷贝任务", error_items
                    for chunk in raw_line.replace("\r", "\n").splitlines():
                        m = RSYNC_PROGRESS_RE.match(chunk)
                        if m:
                            src_bytes_done = int(m.group(1).replace(",", ""))
                            speed_val = float(m.group(3))
                            unit = m.group(4)
                            speed_mbps = self._unit_to_mbps(speed_val, unit)
                            cur_total = min(total_bytes, accumulated_bytes + src_bytes_done)
                            pct = round(min(99.5, (cur_total / total_bytes) * 100.0), 1)
                            eta = int((total_bytes - cur_total) / (speed_mbps * 1024 * 1024)) if speed_mbps > 0.01 else None
                            on_progress(
                                TransferProgress(
                                    copied_bytes=cur_total,
                                    total_bytes=task.total_bytes,
                                    copied_files=accumulated_files,
                                    total_files=total_files,
                                    speed_mbps=round(speed_mbps, 2),
                                    progress_percent=pct,
                                    eta_seconds=eta,
                                    current_file=src.name,
                                )
                            )
                proc.wait()
            except Exception as exc:
                proc.kill()
                item = TransferErrorItem(
                    folder=str(src if src.is_dir() else src.parent),
                    file="" if src.is_dir() else src.name,
                    reason=f"rsync 执行异常: {exc}",
                    detail=str(exc),
                    fatal=True,
                    occurred_at=datetime.now().strftime("%H:%M:%S"),
                )
                error_items.append(item)
                return False, accumulated_bytes, accumulated_files, item.reason, error_items

            if proc.returncode not in (0, 24):
                stderr_text = proc.stderr.read().strip() if proc.stderr else ""
                reason, f_folder, f_file, is_fatal = diagnose_rsync_error(proc.returncode, stderr_text, src)
                item = TransferErrorItem(
                    folder=f_folder,
                    file=f_file,
                    reason=reason,
                    detail=stderr_text[:500],
                    fatal=is_fatal,
                    occurred_at=datetime.now().strftime("%H:%M:%S"),
                )
                error_items.append(item)
                if is_fatal:
                    return False, accumulated_bytes + src_bytes_done, accumulated_files, f"{reason}（出错目录：{f_folder}）", error_items

            if dest.exists():
                s_bytes, s_files = self._count_path(dest)
                accumulated_bytes += s_bytes
                accumulated_files += s_files

        on_progress(
            TransferProgress(
                copied_bytes=task.total_bytes,
                total_bytes=task.total_bytes,
                copied_files=total_files,
                total_files=total_files,
                speed_mbps=0.0,
                progress_percent=100.0,
                eta_seconds=0,
                current_file="拷贝完成，准备校验",
            )
        )
        return True, accumulated_bytes, accumulated_files, None, error_items

    def _copy_with_python(
        self,
        task: TaskRecord,
        source_paths: List[Path],
        target_dir: Path,
        on_progress: ProgressCallback,
        is_cancelled: CancelCheck,
    ) -> Tuple[bool, int, int, Optional[str], List[TransferErrorItem]]:
        """
        跨平台顺序流式拷贝实现（支持带宽限速、2秒时间戳增量跳过、精准出错文件夹定位、致命错误立即中断与非致命单文件记录）。
        """
        file_pairs: List[Tuple[Path, Path, int]] = []
        error_items: List[TransferErrorItem] = []

        for src in source_paths:
            if not src.exists():
                error_items.append(
                    TransferErrorItem(
                        folder=str(src if src.is_dir() else src.parent),
                        file=src.name,
                        reason="源文件夹或文件已不存在",
                        fatal=False,
                        occurred_at=datetime.now().strftime("%H:%M:%S"),
                    )
                )
                continue
            safe_root_name = WINDOWS_INVALID_CHARS_RE.sub("_", src.name)
            if src.is_file():
                try:
                    file_pairs.append((src, target_dir / safe_root_name, src.stat().st_size))
                except OSError as exc:
                    reason, is_fatal = diagnose_os_error(exc)
                    error_items.append(
                        TransferErrorItem(
                            folder=str(src.parent),
                            file=src.name,
                            reason=reason,
                            detail=str(exc),
                            fatal=is_fatal,
                            occurred_at=datetime.now().strftime("%H:%M:%S"),
                        )
                    )
            else:
                for root, _, files in os.walk(src):
                    rel_dir = Path(root).relative_to(src)
                    safe_rel_parts = [WINDOWS_INVALID_CHARS_RE.sub("_", p) for p in rel_dir.parts]
                    dst_dir = target_dir / safe_root_name
                    if safe_rel_parts:
                        dst_dir = dst_dir.joinpath(*safe_rel_parts)
                    for fname in sorted(files):
                        src_f = Path(root) / fname
                        dst_f = dst_dir / WINDOWS_INVALID_CHARS_RE.sub("_", fname)
                        try:
                            file_pairs.append((src_f, dst_f, src_f.stat().st_size))
                        except OSError as exc:
                            reason, is_fatal = diagnose_os_error(exc)
                            error_items.append(
                                TransferErrorItem(
                                    folder=str(src_f.parent),
                                    file=src_f.name,
                                    reason=reason,
                                    detail=str(exc),
                                    fatal=is_fatal,
                                    occurred_at=datetime.now().strftime("%H:%M:%S"),
                                )
                            )

        total_bytes = sum(sz for _, _, sz in file_pairs)
        total_files = len(file_pairs)
        copied_bytes = 0
        copied_files = 0
        bytes_written_actual = 0
        start_ts = time.monotonic()
        last_report_ts = 0.0
        bw_limit_bytes_per_sec = max(1, task.bwlimit_mbps) * 1024 * 1024
        chunk_size = 4 * 1024 * 1024  # 4 MB 大块顺序读写，减少 Windows SMB/USB 往返次数

        for src_f, dst_f, fsize in file_pairs:
            if is_cancelled():
                return False, copied_bytes, copied_files, "用户已取消拷贝任务", error_items

            try:
                dst_f.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                reason, is_fatal = diagnose_os_error(exc)
                item = TransferErrorItem(
                    folder=str(src_f.parent),
                    file=src_f.name,
                    reason=reason,
                    detail=str(exc),
                    fatal=is_fatal,
                    occurred_at=datetime.now().strftime("%H:%M:%S"),
                )
                error_items.append(item)
                if is_fatal:
                    return False, copied_bytes, copied_files, f"{reason}（中断位置：{src_f.parent} / {src_f.name}）", error_items
                continue

            # 增量模式：目标已存在且大小一致、修改时间误差 <= 2s（兼容 exFAT/FAT32）则跳过
            need_copy = True
            if task.incremental and dst_f.exists():
                try:
                    src_st = src_f.stat()
                    dst_st = dst_f.stat()
                    if dst_st.st_size == src_st.st_size and abs(dst_st.st_mtime - src_st.st_mtime) <= 2.0:
                        need_copy = False
                except OSError:
                    need_copy = True

            if need_copy:
                try:
                    with open(src_f, "rb") as fin, open(dst_f, "wb") as fout:
                        while True:
                            if is_cancelled():
                                return False, copied_bytes, copied_files, "用户已取消拷贝任务", error_items
                            buf = fin.read(chunk_size)
                            if not buf:
                                break
                            fout.write(buf)
                            n = len(buf)
                            copied_bytes += n
                            bytes_written_actual += n

                            # 令牌桶式限速（仅超速 >= 50ms 时休眠，避免 Windows 15.6ms 定时粒度拖慢）
                            elapsed = time.monotonic() - start_ts
                            expected_elapsed = bytes_written_actual / bw_limit_bytes_per_sec
                            if expected_elapsed - elapsed >= 0.05:
                                time.sleep(min(0.2, expected_elapsed - elapsed))
                    shutil.copystat(src_f, dst_f, follow_symlinks=True)
                except OSError as exc:
                    reason, is_fatal = diagnose_os_error(exc)
                    item = TransferErrorItem(
                        folder=str(src_f.parent),
                        file=src_f.name,
                        reason=reason,
                        detail=str(exc),
                        fatal=is_fatal,
                        occurred_at=datetime.now().strftime("%H:%M:%S"),
                    )
                    error_items.append(item)
                    if is_fatal:
                        return (
                            False,
                            copied_bytes,
                            copied_files,
                            f"{reason}（中断位置：{src_f.parent} / {src_f.name}）",
                            error_items,
                        )
                    continue
            else:
                copied_bytes += fsize

            copied_files += 1
            now = time.monotonic()
            if now - last_report_ts >= 0.15 or copied_files == total_files:
                last_report_ts = now
                elapsed = max(0.05, now - start_ts)
                speed_mbps = (copied_bytes / (1024 * 1024)) / elapsed
                pct = round((copied_bytes / total_bytes) * 100.0, 1) if total_bytes > 0 else 100.0
                eta = int((total_bytes - copied_bytes) / max(1.0, copied_bytes / elapsed)) if copied_bytes > 0 else None
                on_progress(
                    TransferProgress(
                        copied_bytes=copied_bytes,
                        total_bytes=total_bytes,
                        copied_files=copied_files,
                        total_files=total_files,
                        speed_mbps=round(speed_mbps, 2),
                        progress_percent=min(99.9, pct) if copied_files < total_files else 100.0,
                        eta_seconds=eta,
                        current_file=f"{src_f.parent.name}/{src_f.name}",
                    )
                )

        return True, copied_bytes, copied_files, None, error_items

    def _verify_transfer(
        self,
        source_paths: List[Path],
        target_dir: Path,
        verify_mode: VerifyMode,
        is_cancelled: CancelCheck,
    ) -> Tuple[bool, str]:
        src_total_bytes = 0
        src_total_files = 0
        dst_total_bytes = 0
        dst_total_files = 0
        hash_checked = 0

        for src in source_paths:
            if is_cancelled():
                return False, "校验阶段任务已取消"
            safe_name = WINDOWS_INVALID_CHARS_RE.sub("_", src.name)
            dst = target_dir / safe_name
            if not dst.exists():
                return False, f"校验失败：目标路径缺失 {dst}"

            sb, sf = self._count_path(src)
            db, df = self._count_path(dst)
            src_total_bytes += sb
            src_total_files += sf
            dst_total_bytes += db
            dst_total_files += df

            if verify_mode == VerifyMode.HASH:
                ok, checked, err = self._verify_hash_tree(src, dst, is_cancelled)
                if not ok:
                    return False, err
                hash_checked += checked

        if src_total_files != dst_total_files or src_total_bytes != dst_total_bytes:
            return (
                False,
                f"文件数量或字节数不一致：源 ({src_total_files} 文件 / {src_total_bytes} B) "
                f"!= 目标 ({dst_total_files} 文件 / {dst_total_bytes} B)",
            )

        if verify_mode == VerifyMode.HASH:
            return True, f"HASH 完整性校验通过：共校验 {hash_checked} 个文件，{dst_total_bytes} 字节完全一致。"
        return True, f"快速校验通过：{dst_total_files} 个文件，{dst_total_bytes} 字节全部一致。"

    def _verify_hash_tree(self, src: Path, dst: Path, is_cancelled: CancelCheck) -> Tuple[bool, int, str]:
        checked = 0
        pairs: List[Tuple[Path, Path]] = []
        if src.is_file():
            pairs.append((src, dst))
        else:
            for root, _, files in os.walk(src):
                rel = Path(root).relative_to(src)
                safe_parts = [WINDOWS_INVALID_CHARS_RE.sub("_", p) for p in rel.parts]
                cur_dst = dst.joinpath(*safe_parts) if safe_parts else dst
                for fname in files:
                    pairs.append((Path(root) / fname, cur_dst / WINDOWS_INVALID_CHARS_RE.sub("_", fname)))

        for sf, df in pairs:
            if is_cancelled():
                return False, checked, "校验已取消"
            if not df.exists():
                return False, checked, f"目标文件缺失: {df}"
            if self._file_digest(sf) != self._file_digest(df):
                return False, checked, f"文件校验和不匹配: {sf.name}"
            checked += 1
        return True, checked, "ok"

    @staticmethod
    def _file_digest(path: Path) -> str:
        # 优先使用高速 blake2b（Python 内置 C 实现，速度接近 xxHash 且零第三方依赖）
        h = hashlib.blake2b(digest_size=16)
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()

    @staticmethod
    def _write_copy_report(
        task: TaskRecord,
        source_paths: List[Path],
        target_dir: Path,
        copied_bytes: int,
        copied_files: int,
        verify_detail: str,
    ) -> Path:
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        report_data = {
            "task_id": task.task_id,
            "username": task.username,
            "proposal_code": task.proposal_code,
            "completed_at": now_str,
            "target_path": str(target_dir),
            "source_paths": [str(p) for p in source_paths],
            "copied_files": copied_files,
            "copied_bytes": copied_bytes,
            "verify_mode": task.verify_mode.value,
            "verify_result": verify_detail,
            "incremental": task.incremental,
            "note": task.note,
        }
        json_path = target_dir / f"COPY_REPORT_{task.task_id}.json"
        txt_path = target_dir / f"COPY_REPORT_{task.task_id}.txt"

        json_path.write_text(json.dumps(report_data, ensure_ascii=False, indent=2), encoding="utf-8")
        lines = [
            "============================================================",
            "  MX Beamline DataTrans — 用户实验数据拷贝交付报告",
            "============================================================",
            f"任务编号   : {task.task_id}",
            f"用户账号   : {task.username}",
            f"课题编号   : {task.proposal_code}",
            f"完成时间   : {now_str}",
            f"文件总数   : {copied_files}",
            f"总数据量   : {copied_bytes:,} 字节 ({copied_bytes / (1024 * 1024):.2f} MB)",
            f"校验模式   : {task.verify_mode.value}",
            f"校验结论   : {verify_detail}",
            "------------------------------------------------------------",
            "包含源目录/文件:",
            *[f"  - {p}" for p in source_paths],
            "============================================================",
        ]
        txt_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return txt_path

    @staticmethod
    def _count_path(path: Path) -> Tuple[int, int]:
        if path.is_file():
            return path.stat().st_size, 1
        total_b = 0
        total_f = 0
        for root, _, files in os.walk(path):
            for f in files:
                try:
                    total_b += (Path(root) / f).stat().st_size
                    total_f += 1
                except OSError:
                    continue
        return total_b, total_f

    @staticmethod
    def _unit_to_mbps(val: float, unit: str) -> float:
        u = unit.lower()
        if u.startswith("g"):
            return val * 1024.0
        if u.startswith("m"):
            return val
        if u.startswith("k"):
            return val / 1024.0
        return val / (1024.0 * 1024.0)
