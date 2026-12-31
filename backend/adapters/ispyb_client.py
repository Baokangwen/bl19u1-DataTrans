from __future__ import annotations

import logging
import os
import posixpath
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from backend.config import Settings
from backend.models.schemas import (
    AutoProcSummary,
    BeamlineSession,
    DataCollectionItem,
    UserInfo,
    UserRole,
)

logger = logging.getLogger(__name__)


def calc_dir_stats(path: Path) -> Tuple[int, int]:
    """快速统计目录的总大小与文件数。"""
    if not path.exists():
        return 0, 0
    if path.is_file():
        return path.stat().st_size, 1
    total_bytes = 0
    total_files = 0
    for root, _, files in os.walk(path):
        for name in files:
            fpath = Path(root) / name
            try:
                total_bytes += fpath.stat().st_size
                total_files += 1
            except OSError:
                continue
    return total_bytes, total_files


class ISPyBAdapter:
    """
    ISPyB 数据发现适配器。
    支持三种模式：
      1) mock : 自动生成仿 Pilatus 6M 的本地测试数据集，开箱体验
      2) mysql: 只读直连 ISPyB MariaDB/MySQL（推荐，延迟低、不依赖旧版 REST token）
      3) api  : 通过 ISPyB REST API 获取 Session 与 DataCollection
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._mock_sessions: List[BeamlineSession] = []
        self._mock_collections: Dict[int, List[DataCollectionItem]] = {}
        # 仅在 APP_MODE=mock 沙盒模式下生成模拟数据，生产模式绝不向真实 DATA_ROOT 写任何文件
        if self.settings.is_mock:
            self._ensure_mock_datasets()

    def map_storage_path(self, raw_path: str) -> str:
        """规范化路径并应用路径重映射（清理 MXCuBE 多余 //，支持 /ramdisk -> 挂载点或 mock 沙盒）。"""
        if not raw_path:
            return raw_path
        normalized = posixpath.normpath(raw_path.replace("\\", "/"))
        if self.settings.is_mock:
            sandbox_ramdisk = str(self.settings.effective_data_root)
            if normalized == "/ramdisk" or normalized.startswith("/ramdisk/"):
                rel = normalized[len("/ramdisk") :].lstrip("/")
                return str((Path(sandbox_ramdisk) / rel).resolve())
            return str(Path(raw_path).resolve())

        for src_prefix, dst_prefix in self.settings.parsed_path_rewrite_map.items():
            if normalized == src_prefix or normalized.startswith(src_prefix + "/"):
                return dst_prefix + normalized[len(src_prefix) :]

        # 若 DATA_ROOT 配置为非 /ramdisk 路径（如 Windows 映射盘 Z:\ 或 \\10.30.61.93\ramdisk），自动透明重映射
        data_root_raw = (self.settings.data_root or "").strip()
        if data_root_raw and data_root_raw.replace("\\", "/").rstrip("/") != "/ramdisk":
            if normalized == "/ramdisk" or normalized.startswith("/ramdisk/"):
                rel = normalized[len("/ramdisk") :].lstrip("/")
                base = Path(data_root_raw)
                return str((base / rel) if rel else base)
        return normalized

    def get_sessions_for_user(self, user: UserInfo) -> List[BeamlineSession]:
        mode = self.settings.effective_ispyb_mode
        if mode == "mock":
            return self._get_mock_sessions(user)
        if mode == "mysql":
            return self._get_mysql_sessions(user)
        if mode == "api":
            return self._get_api_sessions(user)
        return []

    def get_collections_for_session(self, user: UserInfo, session_id: int) -> List[DataCollectionItem]:
        mode = self.settings.effective_ispyb_mode
        if mode == "mock":
            return self._get_mock_collections(user, session_id)
        if mode == "mysql":
            return self._get_mysql_collections(user, session_id)
        if mode == "api":
            return self._get_api_collections(user, session_id)
        return []

    def get_allowed_roots_for_user(self, user: UserInfo) -> List[str]:
        """
        汇总当前用户合法可访问的存储根目录：
        - 管理员：开放整个 /ramdisk 便于线站协助排查
        - 普通用户：严格锁定到本人 /ramdisk/<opid+number> 专属目录，
          防止跨 opid 越权，也不受 ISPyB 临时波动影响。
        """
        roots: List[str] = []
        if user.role == UserRole.ADMIN:
            root = str(self.settings.effective_data_root)
            if Path(root).exists():
                roots.append(root)
            return roots

        # 1. 优先按用户名直达本人专属目录（如 /ramdisk/opid501620）
        proposals = user.proposals or [user.username]
        for tpl in self.settings.fallback_templates_list:
            for proposal in proposals:
                candidate = tpl.format(username=user.username, proposal=proposal)
                mapped = self.map_storage_path(candidate)
                if Path(mapped).exists():
                    roots.append(str(Path(mapped).resolve()))

        # 2. 若本地/Mock 模式下仅有 ISPyB 返回目录，且目录名属于当前用户自身课题，则补充进来
        if not roots:
            allowed_tokens = {user.username.lower()} | {p.lower() for p in proposals}
            for sess in self.get_sessions_for_user(user):
                for d in sess.root_directories:
                    mapped = self.map_storage_path(d)
                    parts_low = {part.lower() for part in Path(mapped).parts}
                    if Path(mapped).exists() and (parts_low & allowed_tokens):
                        roots.append(str(Path(mapped).resolve()))

        # 去重且去掉被父目录包含的子目录（按模板优先级保持顺序：/ramdisk/<opid> 永远在第一位）
        unique_paths = list(dict.fromkeys(roots))
        pruned: List[str] = []
        for p in sorted(unique_paths, key=len):
            p_path = Path(p)
            if any(p_path == Path(parent) or Path(parent) in p_path.parents for parent in pruned):
                continue
            pruned.append(p)

        # 若存在多个候选目录，隐藏完全为空的副目录减少干扰
        if len(pruned) > 1:
            non_empty = [p for p in pruned if self._dir_has_any_entry(Path(p))]
            if non_empty:
                pruned = non_empty
        return pruned

    @staticmethod
    def _dir_has_any_entry(path: Path) -> bool:
        try:
            next(path.iterdir())
            return True
        except (StopIteration, OSError):
            return False

    # ------------------------------------------------------------------
    # Mock 实现：在本地沙盒生成仿 Pilatus 6M 数据结构（含 .cbf + autoProc）
    # ------------------------------------------------------------------
    def _ensure_mock_datasets(self) -> None:
        base = self.settings.effective_data_root
        base.mkdir(parents=True, exist_ok=True)

        def create_cbf_series(dir_path: Path, prefix: str, count: int, frame_kb: int = 32) -> None:
            dir_path.mkdir(parents=True, exist_ok=True)
            header = (
                b"###CBF: VERSION 1.5\r\n"
                b"# Detector: PILATUS 6M, S/N 60-0119\r\n"
                b"# Pixel_size 172e-6 m x 172e-6 m\r\n"
                b"# Silicon sensor, thickness 0.000320 m\r\n"
                b"# Beamline: BL19U1 MXCuBE Mock Data\r\n"
            )
            payload = header + (b"\x5a\xa5\x3c\xc3" * max(1, (frame_kb * 1024 - len(header)) // 4))
            for idx in range(1, count + 1):
                fpath = dir_path / f"{prefix}_{idx:04d}.cbf"
                if not fpath.exists():
                    fpath.write_bytes(payload)
            log_file = dir_path / f"{prefix}_collect.log"
            if not log_file.exists():
                log_file.write_text(
                    f"Beamline: {self.settings.beamline_name}\nDetector: Pilatus 6M\nPrefix: {prefix}\nImages: {count}\n",
                    encoding="utf-8",
                )

        def create_autoproc(dir_path: Path, program: str, res: float, sg: str) -> None:
            dir_path.mkdir(parents=True, exist_ok=True)
            mtz = dir_path / f"{program.lower()}_scaled.mtz"
            if not mtz.exists():
                mtz.write_bytes(b"MTZ " + b"\x00\x11\x22\x33" * 2048)
            summary = dir_path / f"{program.lower()}_summary.txt"
            if not summary.exists():
                summary.write_text(
                    f"Program: {program}\nSpaceGroup: {sg}\nHighResolution: {res} A\nCompleteness: 99.4%\n",
                    encoding="utf-8",
                )

        # 课题 mx202601 (mxuser1)
        p1_root = base / "mx202601" / "20261231_BL19U1"
        c1_raw = p1_root / "RAW_DATA" / "lysozyme_xtal01"
        c1_proc = p1_root / "PROCESSED_DATA" / "lysozyme_xtal01" / "autoPROC"
        c2_raw = p1_root / "RAW_DATA" / "kinase_complex_A3"
        c2_proc = p1_root / "PROCESSED_DATA" / "kinase_complex_A3" / "xia2_dials"
        c3_raw = p1_root / "RAW_DATA" / "membrane_prot_B2"
        notes_dir = p1_root / "NOTES"

        create_cbf_series(c1_raw, "lyso_01", count=40, frame_kb=48)
        create_autoproc(c1_proc, "autoPROC", 1.42, "P 43 21 2")
        create_cbf_series(c2_raw, "kinA3_nat", count=60, frame_kb=64)
        create_autoproc(c2_proc, "xia2-DIALS", 1.85, "C 2")
        create_cbf_series(c3_raw, "memB2_sad", count=30, frame_kb=40)
        notes_dir.mkdir(parents=True, exist_ok=True)
        note_file = notes_dir / "beamtime_log.md"
        if not note_file.exists():
            note_file.write_text("# BL19U1 实验记录\n- lysozyme_xtal01 衍射极佳 (1.42 Å)\n- kinase_complex_A3 完整度 99.4%\n", encoding="utf-8")

        # 课题 mx202602 (mxuser2，用于验证权限隔离)
        p2_root = base / "mx202602" / "20261230_BL19U1"
        c4_raw = p2_root / "RAW_DATA" / "antibody_fab_01"
        create_cbf_series(c4_raw, "fab01", count=25, frame_kb=32)

        def mk_proc(path: Path, program: str, status: str, res: Optional[float], sg: Optional[str], comp: Optional[float]) -> AutoProcSummary:
            sz, cnt = calc_dir_stats(path)
            return AutoProcSummary(
                program=program,
                status=status,
                resolution_high=res,
                space_group=sg,
                completeness=comp,
                output_directory=str(path.resolve()),
                size_bytes=sz,
                file_count=cnt,
            )

        c1_sz, c1_cnt = calc_dir_stats(c1_raw)
        c2_sz, c2_cnt = calc_dir_stats(c2_raw)
        c3_sz, c3_cnt = calc_dir_stats(c3_raw)
        c4_sz, c4_cnt = calc_dir_stats(c4_raw)

        self._mock_collections = {
            1001: [
                DataCollectionItem(
                    collection_id=5001,
                    session_id=1001,
                    proposal_code="mx202601",
                    sample_name="Lysozyme-Ref-01",
                    prefix="lyso_01",
                    image_directory=str(c1_raw.resolve()),
                    file_template="lyso_01_####.cbf",
                    number_of_images=40,
                    start_time="2026-12-31 09:15:20",
                    detector="Pilatus 6M",
                    wavelength=0.9791,
                    size_bytes=c1_sz,
                    file_count=c1_cnt,
                    exists_on_disk=True,
                    auto_procs=[mk_proc(c1_proc, "autoPROC", "SUCCESS", 1.42, "P 43 21 2", 99.6)],
                ),
                DataCollectionItem(
                    collection_id=5002,
                    session_id=1001,
                    proposal_code="mx202601",
                    sample_name="Kinase-Inhibitor-A3",
                    prefix="kinA3_nat",
                    image_directory=str(c2_raw.resolve()),
                    file_template="kinA3_nat_####.cbf",
                    number_of_images=60,
                    start_time="2026-12-31 11:42:08",
                    detector="Pilatus 6M",
                    wavelength=0.9791,
                    size_bytes=c2_sz,
                    file_count=c2_cnt,
                    exists_on_disk=True,
                    auto_procs=[mk_proc(c2_proc, "xia2-DIALS", "SUCCESS", 1.85, "C 2", 99.4)],
                ),
                DataCollectionItem(
                    collection_id=5003,
                    session_id=1001,
                    proposal_code="mx202601",
                    sample_name="MembraneProt-SeMet-B2",
                    prefix="memB2_sad",
                    image_directory=str(c3_raw.resolve()),
                    file_template="memB2_sad_####.cbf",
                    number_of_images=30,
                    start_time="2026-12-31 15:10:45",
                    detector="Pilatus 6M",
                    wavelength=0.9785,
                    size_bytes=c3_sz,
                    file_count=c3_cnt,
                    exists_on_disk=True,
                    is_collecting=True,
                    auto_procs=[],
                ),
            ],
            1002: [
                DataCollectionItem(
                    collection_id=5004,
                    session_id=1002,
                    proposal_code="mx202602",
                    sample_name="Antibody-Fab-01",
                    prefix="fab01",
                    image_directory=str(c4_raw.resolve()),
                    file_template="fab01_####.cbf",
                    number_of_images=25,
                    start_time="2026-12-30 14:20:00",
                    detector="Pilatus 6M",
                    wavelength=0.9792,
                    size_bytes=c4_sz,
                    file_count=c4_cnt,
                    exists_on_disk=True,
                    auto_procs=[],
                ),
            ],
        }

        s1_sz, _ = calc_dir_stats(p1_root)
        s2_sz, _ = calc_dir_stats(p2_root)
        self._mock_sessions = [
            BeamlineSession(
                session_id=1001,
                proposal_code="mx202601",
                beamline_name=self.settings.beamline_name,
                start_date="2026-12-31 08:00:00",
                end_date="2027-01-01 08:00:00",
                title="2026冬季机时 - 激酶复合物晶体衍射实验",
                root_directories=[str(p1_root.resolve())],
                collection_count=3,
                total_size_bytes=s1_sz,
            ),
            BeamlineSession(
                session_id=1002,
                proposal_code="mx202602",
                beamline_name=self.settings.beamline_name,
                start_date="2026-12-30 08:00:00",
                end_date="2026-12-31 08:00:00",
                title="抗体 Fab 晶体高分辨率数据采集",
                root_directories=[str(p2_root.resolve())],
                collection_count=1,
                total_size_bytes=s2_sz,
            ),
        ]

    def _get_mock_sessions(self, user: UserInfo) -> List[BeamlineSession]:
        if user.role == UserRole.ADMIN:
            return list(self._mock_sessions)
        allowed = {p.lower() for p in user.proposals}
        return [s for s in self._mock_sessions if s.proposal_code.lower() in allowed]

    def _get_mock_collections(self, user: UserInfo, session_id: int) -> List[DataCollectionItem]:
        allowed_sessions = {s.session_id for s in self._get_mock_sessions(user)}
        if session_id not in allowed_sessions:
            return []
        return list(self._mock_collections.get(session_id, []))

    # ------------------------------------------------------------------
    # MySQL 只读直连 ISPyB 实现（经典 ISPyB Schema）
    # ------------------------------------------------------------------
    def _mysql_connect(self):
        import pymysql

        return pymysql.connect(
            host=self.settings.ispyb_db_host,
            port=self.settings.ispyb_db_port,
            user=self.settings.ispyb_db_user,
            password=self.settings.ispyb_db_password,
            database=self.settings.ispyb_db_name,
            charset="utf8mb4",
            cursorclass=pymysql.cursors.DictCursor,
            connect_timeout=5,
            read_timeout=10,
        )

    def _get_mysql_sessions(self, user: UserInfo) -> List[BeamlineSession]:
        sessions: List[BeamlineSession] = []
        try:
            with self._mysql_connect() as conn, conn.cursor() as cur:
                if user.role == UserRole.ADMIN:
                    cur.execute(
                        """
                        SELECT s.sessionId, CONCAT(p.proposalCode, p.proposalNumber) AS proposalCode,
                               s.beamLineName, s.startDate, s.endDate, COALESCE(p.title, '') AS title,
                               COUNT(dc.dataCollectionId) AS dcCount
                        FROM BLSession s
                        JOIN Proposal p ON s.proposalId = p.proposalId
                        LEFT JOIN DataCollectionGroup dcg ON dcg.sessionId = s.sessionId
                        LEFT JOIN DataCollection dc ON dc.dataCollectionGroupId = dcg.dataCollectionGroupId
                        GROUP BY s.sessionId
                        ORDER BY s.startDate DESC
                        LIMIT 50
                        """
                    )
                else:
                    proposals = user.proposals or [user.username]
                    placeholders = ",".join(["%s"] * len(proposals))
                    cur.execute(
                        f"""
                        SELECT DISTINCT s.sessionId, CONCAT(p.proposalCode, p.proposalNumber) AS proposalCode,
                               s.beamLineName, s.startDate, s.endDate, COALESCE(p.title, '') AS title,
                               COUNT(dc.dataCollectionId) AS dcCount
                        FROM BLSession s
                        JOIN Proposal p ON s.proposalId = p.proposalId
                        LEFT JOIN Person prop_per ON p.personId = prop_per.personId
                        LEFT JOIN Session_has_Person shp ON shp.sessionId = s.sessionId
                        LEFT JOIN Person sess_per ON sess_per.personId = shp.personId
                        LEFT JOIN DataCollectionGroup dcg ON dcg.sessionId = s.sessionId
                        LEFT JOIN DataCollection dc ON dc.dataCollectionGroupId = dcg.dataCollectionGroupId
                        WHERE CONCAT(p.proposalCode, p.proposalNumber) IN ({placeholders})
                           OR prop_per.login = %s
                           OR sess_per.login = %s
                        GROUP BY s.sessionId
                        ORDER BY s.startDate DESC
                        LIMIT 30
                        """,
                        (*proposals, user.username, user.username),
                    )
                rows = cur.fetchall()
                for row in rows:
                    sid = int(row["sessionId"])
                    # 聚合该 Session 下涉及的目录根（将 .../RAW_DATA/... 自动抬升一级以同时覆盖同级 PROCESSED_DATA）
                    cur.execute(
                        """
                        SELECT DISTINCT dc.imageDirectory
                        FROM DataCollection dc
                        JOIN DataCollectionGroup dcg ON dc.dataCollectionGroupId = dcg.dataCollectionGroupId
                        WHERE dcg.sessionId = %s AND dc.imageDirectory IS NOT NULL
                        """,
                        (sid,),
                    )
                    raw_dirs = [
                        self._lift_above_raw_data(r["imageDirectory"])
                        for r in cur.fetchall()
                        if r.get("imageDirectory")
                    ]
                    dirs = [self.map_storage_path(d) for d in raw_dirs]
                    root_dirs = self._common_parent_roots(dirs)
                    sessions.append(
                        BeamlineSession(
                            session_id=sid,
                            proposal_code=str(row["proposalCode"]),
                            beamline_name=str(row.get("beamLineName") or self.settings.beamline_name),
                            start_date=self._fmt_dt(row.get("startDate")),
                            end_date=self._fmt_dt(row.get("endDate")),
                            title=str(row.get("title") or ""),
                            root_directories=root_dirs,
                            collection_count=int(row.get("dcCount") or 0),
                        )
                    )
        except Exception as exc:
            logger.error("ISPyB MySQL query sessions failed: %s", exc)
        return sessions

    def _get_mysql_collections(self, user: UserInfo, session_id: int) -> List[DataCollectionItem]:
        allowed_ids = {s.session_id for s in self._get_mysql_sessions(user)}
        if session_id not in allowed_ids:
            return []

        items: List[DataCollectionItem] = []
        try:
            with self._mysql_connect() as conn, conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT dc.dataCollectionId, dcg.sessionId,
                           CONCAT(p.proposalCode, p.proposalNumber) AS proposalCode,
                           COALESCE(bs.name, dc.imagePrefix, 'Unknown') AS sampleName,
                           COALESCE(dc.imagePrefix, '') AS prefix,
                           COALESCE(dc.imageDirectory, '') AS imageDirectory,
                           COALESCE(dc.fileTemplate, '') AS fileTemplate,
                           COALESCE(dc.numberOfImages, 0) AS numberOfImages,
                           dc.startTime, dc.wavelength
                    FROM DataCollection dc
                    JOIN DataCollectionGroup dcg ON dc.dataCollectionGroupId = dcg.dataCollectionGroupId
                    JOIN BLSession s ON dcg.sessionId = s.sessionId
                    JOIN Proposal p ON s.proposalId = p.proposalId
                    LEFT JOIN BLSample bs ON dcg.blSampleId = bs.blSampleId
                    WHERE dcg.sessionId = %s
                    ORDER BY dc.startTime DESC
                    LIMIT 200
                    """,
                    (session_id,),
                )
                for row in cur.fetchall():
                    mapped_dir = self.map_storage_path(str(row["imageDirectory"]))
                    exists = bool(mapped_dir) and Path(mapped_dir).exists()
                    sz, cnt = calc_dir_stats(Path(mapped_dir)) if exists else (0, 0)

                    # 查询关联的自动处理记录
                    cur.execute(
                        """
                        SELECT app.processingPrograms AS program,
                               app.processingStatus AS status,
                               ap.spaceGroup,
                               aps.resolutionLimitHigh,
                               aps.completeness,
                               att.filePath AS outputDir
                        FROM AutoProcIntegration api
                        JOIN AutoProcProgram app ON api.autoProcProgramId = app.autoProcProgramId
                        LEFT JOIN AutoProcScaling_has_Int apsi ON apsi.autoProcIntegrationId = api.autoProcIntegrationId
                        LEFT JOIN AutoProcScaling apsc ON apsc.autoProcScalingId = apsi.autoProcScalingId
                        LEFT JOIN AutoProc ap ON ap.autoProcId = apsc.autoProcId
                        LEFT JOIN AutoProcScalingStatistics aps ON aps.autoProcScalingId = apsc.autoProcScalingId AND aps.scalingStatisticsType = 'overall'
                        LEFT JOIN AutoProcProgramAttachment att ON att.autoProcProgramId = app.autoProcProgramId
                        WHERE api.dataCollectionId = %s
                        GROUP BY app.autoProcProgramId
                        LIMIT 5
                        """,
                        (row["dataCollectionId"],),
                    )
                    auto_procs: List[AutoProcSummary] = []
                    for prow in cur.fetchall():
                        out_dir = self.map_storage_path(prow["outputDir"]) if prow.get("outputDir") else None
                        p_sz, p_cnt = calc_dir_stats(Path(out_dir)) if (out_dir and Path(out_dir).exists()) else (0, 0)
                        status_val = "SUCCESS" if prow.get("status") in (1, True, "SUCCESS") else "FAILED"
                        auto_procs.append(
                            AutoProcSummary(
                                program=str(prow.get("program") or "AutoProc"),
                                status=status_val,
                                resolution_high=float(prow["resolutionLimitHigh"]) if prow.get("resolutionLimitHigh") else None,
                                space_group=str(prow["spaceGroup"]) if prow.get("spaceGroup") else None,
                                completeness=float(prow["completeness"]) if prow.get("completeness") else None,
                                output_directory=out_dir,
                                size_bytes=p_sz,
                                file_count=p_cnt,
                            )
                        )

                    items.append(
                        DataCollectionItem(
                            collection_id=int(row["dataCollectionId"]),
                            session_id=int(row["sessionId"]),
                            proposal_code=str(row["proposalCode"]),
                            sample_name=str(row["sampleName"]),
                            prefix=str(row["prefix"]),
                            image_directory=mapped_dir,
                            file_template=str(row["fileTemplate"]),
                            number_of_images=int(row["numberOfImages"]),
                            start_time=self._fmt_dt(row.get("startTime")),
                            detector="Pilatus 6M",
                            wavelength=float(row["wavelength"]) if row.get("wavelength") else None,
                            size_bytes=sz,
                            file_count=cnt,
                            exists_on_disk=exists,
                            auto_procs=auto_procs,
                        )
                    )
        except Exception as exc:
            logger.error("ISPyB MySQL query collections failed: %s", exc)
        return items

    # ------------------------------------------------------------------
    # ISPyB REST API 预留实现（不同光源 ISPyB/EXI REST 路由略有差异，按标准接口封装）
    # ------------------------------------------------------------------
    def _get_api_sessions(self, user: UserInfo) -> List[BeamlineSession]:
        if not self.settings.ispyb_api_url:
            return []
        import httpx

        sessions: List[BeamlineSession] = []
        try:
            url = f"{self.settings.ispyb_api_url.rstrip('/')}/sessions/list"
            resp = httpx.get(url, params={"username": user.username, "site": self.settings.ispyb_api_site}, timeout=8.0)
            resp.raise_for_status()
            for row in resp.json():
                sessions.append(
                    BeamlineSession(
                        session_id=int(row.get("sessionId", 0)),
                        proposal_code=str(row.get("proposalCode", user.username)),
                        beamline_name=str(row.get("beamLineName", self.settings.beamline_name)),
                        start_date=str(row.get("startDate", "")),
                        end_date=str(row.get("endDate", "")),
                        title=str(row.get("title", "")),
                        root_directories=[self.map_storage_path(d) for d in row.get("rootDirectories", [])],
                        collection_count=int(row.get("collectionCount", 0)),
                    )
                )
        except Exception as exc:
            logger.error("ISPyB REST API sessions failed: %s", exc)
        return sessions

    def _get_api_collections(self, user: UserInfo, session_id: int) -> List[DataCollectionItem]:
        if not self.settings.ispyb_api_url:
            return []
        import httpx

        items: List[DataCollectionItem] = []
        try:
            url = f"{self.settings.ispyb_api_url.rstrip('/')}/session/{session_id}/datacollections"
            resp = httpx.get(url, timeout=8.0)
            resp.raise_for_status()
            for row in resp.json():
                mapped_dir = self.map_storage_path(str(row.get("imageDirectory", "")))
                exists = bool(mapped_dir) and Path(mapped_dir).exists()
                sz, cnt = calc_dir_stats(Path(mapped_dir)) if exists else (0, 0)
                items.append(
                    DataCollectionItem(
                        collection_id=int(row.get("dataCollectionId", 0)),
                        session_id=session_id,
                        proposal_code=str(row.get("proposalCode", user.username)),
                        sample_name=str(row.get("sampleName", "Sample")),
                        prefix=str(row.get("imagePrefix", "")),
                        image_directory=mapped_dir,
                        file_template=str(row.get("fileTemplate", "")),
                        number_of_images=int(row.get("numberOfImages", 0)),
                        start_time=str(row.get("startTime", "")),
                        size_bytes=sz,
                        file_count=cnt,
                        exists_on_disk=exists,
                    )
                )
        except Exception as exc:
            logger.error("ISPyB REST API collections failed: %s", exc)
        return items

    @staticmethod
    def _fmt_dt(val) -> str:
        if isinstance(val, datetime):
            return val.strftime("%Y-%m-%d %H:%M:%S")
        return str(val or "")

    @staticmethod
    def _lift_above_raw_data(raw_path: str) -> str:
        """
        将 /ramdisk/visitor/opid501620/bl19u1/20270101/RAW_DATA/Sample-1 规范化并抬升至
        /ramdisk/visitor/opid501620/bl19u1/20270101，确保同级 PROCESSED_DATA 一并可见。
        """
        norm = posixpath.normpath(raw_path.replace("\\", "/"))
        marker = "/RAW_DATA"
        idx = norm.find(marker)
        if idx > 0:
            return norm[:idx]
        return norm

    @staticmethod
    def _common_parent_roots(dirs: List[str]) -> List[str]:
        existing = [str(Path(d).resolve()) for d in dirs if d and Path(d).exists()]
        if not existing:
            # 即使远程路径在本机尚未挂载，也保留规范化后的目录供查看/诊断
            return sorted(set(d for d in dirs if d))[:5]
        try:
            common = os.path.commonpath(existing)
            # 防止公共路径直接退化到 / 或 /ramdisk 或 /ramdisk/visitor 根
            low_common = common.replace("\\", "/").rstrip("/").lower()
            if not low_common.endswith(("/ramdisk", "/ramdisk/visitor")) and low_common not in ("", "/"):
                return [common]
        except ValueError:
            pass
        return sorted(set(existing))
