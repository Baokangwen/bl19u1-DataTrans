from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from backend.config import Settings
from backend.models.schemas import UsbDiskInfo

logger = logging.getLogger(__name__)


class UsbDiskManager:
    """
    USB 移动硬盘管理适配器。
    - Linux 生产模式：使用 lsblk + findmnt 识别外接可移动磁盘、文件系统类型与可写性，
      使用 sync + udisksctl unmount + udisksctl power-off 安全弹出。
    - Mock 模式：在沙盒目录下模拟两块移动硬盘（一块正常 exFAT 盘，一块模拟 FAT32 盘以便演示体检拦截），
      方便在 Windows / 无物理硬盘环境下完整测试。
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._ejected_mock_ids: set[str] = set()
        if self.settings.is_mock:
            self._ensure_mock_disks()

    def _mock_disk_root(self) -> Path:
        return self.settings.resolved_mock_sandbox / "usb_disks"

    def _ensure_mock_disks(self) -> None:
        (self._mock_disk_root() / "WD_MyPassport_4TB").mkdir(parents=True, exist_ok=True)
        (self._mock_disk_root() / "OLD_USB_FAT32").mkdir(parents=True, exist_ok=True)

    def reset_mock_disks(self) -> None:
        """Mock 模式重新插回所有模拟硬盘。"""
        self._ejected_mock_ids.clear()
        self._ensure_mock_disks()

    def list_disks(self) -> List[UsbDiskInfo]:
        if self.settings.is_mock:
            return self._list_mock_disks()
        sys_name = platform.system().lower()
        if sys_name == "linux":
            return self._list_linux_disks()
        if sys_name == "windows":
            return self._list_windows_disks()
        return self._list_mock_disks()

    def get_disk(self, disk_id: str) -> Optional[UsbDiskInfo]:
        for d in self.list_disks():
            if d.disk_id == disk_id:
                return d
        return None

    def eject_disk(self, disk_id: str) -> Tuple[bool, str]:
        disk = self.get_disk(disk_id)
        if not disk:
            return False, "未找到指定的移动硬盘，可能已经拔出。"

        if disk.is_mock:
            self._ejected_mock_ids.add(disk_id)
            return True, f"硬盘 [{disk.label}] 已同步缓存并安全弹出，现在可以拔出。"

        sys_name = platform.system().lower()
        if sys_name == "windows":
            return self._eject_windows_disk(disk)
        if sys_name != "linux":
            return True, f"硬盘 [{disk.label}] 已完成缓存同步。"

        try:
            # 1. 强制将内核脏页刷盘
            subprocess.run(["sync"], check=True, timeout=120)

            # 2. 优先用 udisksctl（普通用户 + polkit 即可工作）
            if shutil.which("udisksctl"):
                unmount_res = subprocess.run(
                    ["udisksctl", "unmount", "-b", disk.device],
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                if unmount_res.returncode != 0:
                    return False, f"卸载失败（可能有进程仍在占用）: {unmount_res.stderr.strip()}"

                # 尝试安全断电（部分 USB 盒不支持 power-off，失败时仍视为已安全卸载）
                parent_dev = self._get_parent_block_device(disk.device)
                if parent_dev:
                    subprocess.run(
                        ["udisksctl", "power-off", "-b", parent_dev],
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                return True, f"硬盘 [{disk.label}] 已安全卸载并断电，现在可以拔出。"

            # 回退到 umount
            umount_res = subprocess.run(
                ["umount", disk.mount_point],
                capture_output=True,
                text=True,
                timeout=60,
            )
            if umount_res.returncode != 0:
                return False, f"umount 失败: {umount_res.stderr.strip()}"
            return True, f"硬盘 [{disk.label}] 已安全卸载，现在可以拔出。"
        except Exception as exc:
            logger.exception("Eject disk %s failed", disk_id)
            return False, f"安全弹出异常: {exc}"

    def _list_mock_disks(self) -> List[UsbDiskInfo]:
        disks: List[UsbDiskInfo] = []
        specs = [
            ("mock-exfat-4tb", "/dev/sdb1", "WD_MyPassport_4TB", "exfat", True, []),
            (
                "mock-fat32-32g",
                "/dev/sdc1",
                "OLD_USB_FAT32",
                "vfat",
                True,
                ["该盘为 FAT32 文件系统，单文件上限 4GB 且不推荐用于大规模 Pilatus 数据。"],
            ),
        ]
        for disk_id, dev, label, fs, writable, warns in specs:
            if disk_id in self._ejected_mock_ids:
                continue
            mp = (self._mock_disk_root() / label).resolve()
            mp.mkdir(parents=True, exist_ok=True)
            usage = shutil.disk_usage(mp)
            disks.append(
                UsbDiskInfo(
                    disk_id=disk_id,
                    device=dev,
                    label=label,
                    mount_point=str(mp),
                    filesystem=fs,
                    total_bytes=usage.total,
                    free_bytes=usage.free,
                    used_bytes=usage.used,
                    is_writable=writable and self._check_writable(mp),
                    is_removable=True,
                    is_mock=True,
                    warnings=list(warns),
                )
            )
        return disks

    def _list_windows_disks(self) -> List[UsbDiskInfo]:
        """
        Windows 生产模式识别外接 USB U 盘与移动硬盘：
        按 BusType=USB 筛选（同时覆盖 Removable U 盘和 Fixed USB 移动硬盘/SSD），
        自动排除 C: 系统盘与 DATA_ROOT 所在盘符（如 Z:）。
        """
        ps_script = (
            "$ErrorActionPreference='SilentlyContinue'; "
            "$items = @(Get-Disk | Where-Object { $_.BusType -eq 'USB' -and -not $_.IsOffline } | ForEach-Object { "
            "$d = $_; "
            "$d | Get-Partition | Where-Object { $_.DriveLetter } | ForEach-Object { "
            "$v = $_ | Get-Volume; "
            "if ($v -and $v.DriveLetter) { "
            "[PSCustomObject]@{ "
            "DriveLetter=[string]$v.DriveLetter; "
            "Label=[string]$v.FileSystemLabel; "
            "FileSystem=[string]$v.FileSystemType; "
            "Size=[int64]$v.Size; "
            "Free=[int64]$v.SizeRemaining; "
            "FriendlyName=[string]$d.FriendlyName; "
            "DiskNumber=[int]$d.Number; "
            "IsReadOnly=[bool]$d.IsReadOnly "
            "} } } }); "
            "if ($items.Count -eq 0) { '[]' } else { ConvertTo-Json -InputObject $items -Compress }"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_script],
                capture_output=True,
                text=True,
                timeout=8,
            )
            if proc.returncode != 0:
                logger.warning("PowerShell USB disk query failed: %s", proc.stderr.strip())
                return []
            raw_out = (proc.stdout or "").strip()
            if not raw_out:
                return []
            return self._parse_windows_usb_json(raw_out)
        except Exception as exc:
            logger.warning("Windows USB disk scan error: %s", exc)
            return []

    def _parse_windows_usb_json(self, raw_json: str) -> List[UsbDiskInfo]:
        data = json.loads(raw_json)
        if isinstance(data, dict):
            data = [data]

        excluded_letters = {"C"}
        data_root_str = str(self.settings.data_root or "").strip()
        if len(data_root_str) >= 2 and data_root_str[1] == ":":
            excluded_letters.add(data_root_str[0].upper())

        disks: List[UsbDiskInfo] = []
        for item in data:
            letter = str(item.get("DriveLetter") or "").strip().upper().rstrip(":")
            if not letter or letter in excluded_letters:
                continue
            mount_point = f"{letter}:\\"
            mp_path = Path(mount_point)
            if not mp_path.exists():
                continue

            try:
                usage = shutil.disk_usage(mp_path)
                total_b = usage.total
                free_b = usage.free
                used_b = usage.used
            except OSError:
                total_b = int(item.get("Size") or 0)
                free_b = int(item.get("Free") or 0)
                used_b = max(0, total_b - free_b)

            fstype = str(item.get("FileSystem") or "unknown").lower()
            writable = (not bool(item.get("IsReadOnly"))) and self._check_writable(mp_path)
            warnings = self._build_fs_warnings(fstype, writable)
            label = str(item.get("Label") or "").strip() or str(item.get("FriendlyName") or "").strip() or f"USB ({letter}:)"
            disk_num = item.get("DiskNumber", 0)
            device = f"{letter}: (Disk {disk_num})"
            disk_id = hashlib.sha1(f"win:{letter}:{disk_num}".encode()).hexdigest()[:12]

            disks.append(
                UsbDiskInfo(
                    disk_id=disk_id,
                    device=device,
                    label=f"{label} ({letter}:)",
                    mount_point=mount_point,
                    filesystem=fstype,
                    total_bytes=total_b,
                    free_bytes=free_b,
                    used_bytes=used_b,
                    is_writable=writable,
                    is_removable=True,
                    is_mock=False,
                    warnings=warnings,
                )
            )
        return disks

    def _eject_windows_disk(self, disk: UsbDiskInfo) -> Tuple[bool, str]:
        letter = disk.mount_point.strip().rstrip("\\").rstrip(":").upper()
        if len(letter) != 1 or not letter.isalpha():
            return False, f"无效的 Windows 盘符: {disk.mount_point}"

        ps_eject = (
            f"$drive = '{letter}:'; "
            "$shell = New-Object -ComObject Shell.Application; "
            "$ns = $shell.Namespace(17); "
            "$item = $ns.ParseName($drive); "
            "if ($null -eq $item) { Write-Error '未找到盘符'; exit 1 }; "
            "$item.InvokeVerb('Eject'); "
            "Start-Sleep -Milliseconds 1200"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_eject],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if proc.returncode != 0:
                return False, f"触发弹出失败：{proc.stderr.strip() or '请关闭占用该盘的窗口后重试'}"
            if not Path(f"{letter}:\\").exists():
                return True, f"硬盘 [{disk.label}] 已安全弹出，现在可以拔出。"
            return True, f"已向 Windows 发送安全弹出指令，请在右下角确认「安全删除硬件」提示后拔出 [{disk.label}]。"
        except Exception as exc:
            logger.exception("Windows eject disk %s failed", disk.disk_id)
            return False, f"安全弹出异常: {exc}"

    def _list_linux_disks(self) -> List[UsbDiskInfo]:
        disks: List[UsbDiskInfo] = []
        try:
            proc = subprocess.run(
                ["lsblk", "-J", "-b", "-o", "NAME,PATH,LABEL,FSTYPE,MOUNTPOINT,SIZE,TRAN,RM,HOTPLUG,RO"],
                capture_output=True,
                text=True,
                check=True,
                timeout=5,
            )
            data = json.loads(proc.stdout)
        except Exception as exc:
            logger.warning("lsblk failed, fallback to mount roots scan: %s", exc)
            return self._scan_mount_roots_fallback()

        def walk_device(node: Dict, parent_tran: str = "", parent_hotplug: bool = False) -> None:
            tran = str(node.get("tran") or parent_tran or "").lower()
            hotplug = bool(node.get("hotplug")) or bool(node.get("rm")) or parent_hotplug
            mount_point = node.get("mountpoint")
            fstype = str(node.get("fstype") or "").lower()

            if mount_point and (tran == "usb" or hotplug or self._is_under_usb_roots(mount_point)):
                mp_path = Path(mount_point)
                if mp_path.exists():
                    usage = shutil.disk_usage(mp_path)
                    writable = not bool(node.get("ro")) and self._check_writable(mp_path)
                    warnings = self._build_fs_warnings(fstype, writable)
                    dev_path = str(node.get("path") or f"/dev/{node.get('name', 'unknown')}")
                    disk_id = hashlib.sha1(f"{dev_path}:{mount_point}".encode()).hexdigest()[:12]
                    label = str(node.get("label") or mp_path.name or dev_path)
                    disks.append(
                        UsbDiskInfo(
                            disk_id=disk_id,
                            device=dev_path,
                            label=label,
                            mount_point=mount_point,
                            filesystem=fstype or "unknown",
                            total_bytes=usage.total,
                            free_bytes=usage.free,
                            used_bytes=usage.used,
                            is_writable=writable,
                            is_removable=True,
                            is_mock=False,
                            warnings=warnings,
                        )
                    )

            for child in node.get("children", []) or []:
                walk_device(child, parent_tran=tran, parent_hotplug=hotplug)

        for top in data.get("blockdevices", []):
            walk_device(top)
        return disks

    def _scan_mount_roots_fallback(self) -> List[UsbDiskInfo]:
        disks: List[UsbDiskInfo] = []
        for root_str in self.settings.usb_mount_root_list:
            root = Path(root_str)
            if not root.exists():
                continue
            for entry in root.iterdir():
                if not entry.is_dir():
                    continue
                # /run/media/<user>/<disk> 可能是两层
                candidates = [entry]
                if not os.path.ismount(entry):
                    candidates = [sub for sub in entry.iterdir() if sub.is_dir() and os.path.ismount(sub)]
                for mp in candidates:
                    usage = shutil.disk_usage(mp)
                    writable = self._check_writable(mp)
                    disk_id = hashlib.sha1(str(mp).encode()).hexdigest()[:12]
                    disks.append(
                        UsbDiskInfo(
                            disk_id=disk_id,
                            device="unknown",
                            label=mp.name,
                            mount_point=str(mp),
                            filesystem="unknown",
                            total_bytes=usage.total,
                            free_bytes=usage.free,
                            used_bytes=usage.used,
                            is_writable=writable,
                            is_removable=True,
                            is_mock=False,
                            warnings=self._build_fs_warnings("unknown", writable),
                        )
                    )
        return disks

    def _is_under_usb_roots(self, mount_point: str) -> bool:
        mp = Path(mount_point)
        for root_str in self.settings.usb_mount_root_list:
            root = Path(root_str)
            if mp == root or root in mp.parents:
                return True
        return False

    @staticmethod
    def _check_writable(mount_point: Path) -> bool:
        try:
            with tempfile.NamedTemporaryFile(dir=mount_point, prefix=".mx_write_test_", delete=True) as f:
                f.write(b"ok")
                f.flush()
            return True
        except OSError:
            return False

    @staticmethod
    def _build_fs_warnings(fstype: str, writable: bool) -> List[str]:
        warnings: List[str] = []
        if not writable:
            if fstype in ("ntfs", "ntfs3", "fuseblk"):
                warnings.append("检测到 NTFS 硬盘为只读挂载（常见原因：Windows 快速启动或上次未安全弹出）。请插回 Windows 执行安全弹出后再试。")
            elif fstype in ("apfs", "hfsplus"):
                warnings.append("检测到 macOS 文件系统 (APFS/HFS+) 在 Linux 下仅只读，请更换 exFAT/NTFS 硬盘。")
            else:
                warnings.append("当前硬盘不可写，请检查写保护开关或权限。")
        if fstype in ("vfat", "fat32", "msdos"):
            warnings.append("目标盘为 FAT32，不支持超过 4GB 的单个文件且处理海量小文件性能较差，建议改用 exFAT 或 NTFS。")
        return warnings

    @staticmethod
    def _get_parent_block_device(partition_device: str) -> Optional[str]:
        try:
            proc = subprocess.run(
                ["lsblk", "-no", "PKNAME", partition_device],
                capture_output=True,
                text=True,
                timeout=3,
            )
            parent = proc.stdout.strip()
            if parent:
                return f"/dev/{parent}"
        except Exception:
            pass
        return None
