from __future__ import annotations

import os
import re
from pathlib import Path
from typing import List, Sequence, Tuple

# Windows (NTFS/exFAT/FAT32) 不允许的文件名字符
WINDOWS_INVALID_CHARS_RE = re.compile(r'[:*?"<>|]')


class PathAccessError(PermissionError):
    """路径越权或非法路径异常。"""


def ensure_path_allowed(candidate: str, allowed_roots: Sequence[str]) -> Path:
    """
    严格校验 candidate 必须落在 allowed_roots 中某一个白名单根目录之下。
    使用 Path.resolve() 抵御 '../' 和软链接逃逸攻击。
    """
    if not candidate or not allowed_roots:
        raise PathAccessError("未授权的路径访问请求。")

    target = Path(candidate).resolve()
    for root_str in allowed_roots:
        root = Path(root_str).resolve()
        if target == root or root in target.parents:
            return target
    raise PathAccessError(f"路径越权：不允许访问白名单以外的目录 ({candidate})")


def sanitize_rel_subdir(subdir: str) -> str:
    """清洗用户指定的目标硬盘子目录名称，防目录穿越与非法字符。"""
    if not subdir:
        return ""
    cleaned = subdir.replace("\\", "/").strip("/")
    parts: List[str] = []
    for part in cleaned.split("/"):
        part = part.strip()
        if not part or part in (".", ".."):
            continue
        part = WINDOWS_INVALID_CHARS_RE.sub("_", part)
        parts.append(part)
    return "/".join(parts)


def scan_sources_metadata(
    source_paths: Sequence[Path],
    max_invalid_samples: int = 20,
) -> Tuple[int, int, int, List[str]]:
    """
    扫描待拷贝源路径，返回：
      (total_bytes, total_files, max_single_file_bytes, invalid_windows_name_samples)
    """
    total_bytes = 0
    total_files = 0
    max_single_file = 0
    invalid_names: List[str] = []
    seen_files: set[Path] = set()

    def inspect_file(fpath: Path, rel_display: str) -> None:
        nonlocal total_bytes, total_files, max_single_file
        if fpath in seen_files:
            return
        seen_files.add(fpath)
        try:
            st = fpath.stat()
            size = st.st_size
            total_bytes += size
            total_files += 1
            if size > max_single_file:
                max_single_file = size
        except OSError:
            return

        if len(invalid_names) < max_invalid_samples and WINDOWS_INVALID_CHARS_RE.search(fpath.name):
            invalid_names.append(rel_display)

    for src in source_paths:
        if not src.exists():
            continue
        if src.is_file():
            inspect_file(src, src.name)
            continue
        for root, dirs, files in os.walk(src):
            root_path = Path(root)
            for dname in dirs:
                if len(invalid_names) < max_invalid_samples and WINDOWS_INVALID_CHARS_RE.search(dname):
                    invalid_names.append(str((root_path / dname).relative_to(src.parent)))
            for fname in files:
                fpath = root_path / fname
                inspect_file(fpath, str(fpath.relative_to(src.parent)))

    return total_bytes, total_files, max_single_file, invalid_names
