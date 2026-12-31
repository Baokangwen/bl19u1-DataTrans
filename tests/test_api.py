from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.config import Settings
from backend.main import create_app


@pytest.fixture()
def client(tmp_path: Path):
    cfg = Settings(
        app_mode="mock",
        auth_mode="mock",
        ispyb_mode="mock",
        beamline_name="BL19U1",
        audit_db_path=str(tmp_path / "audit.db"),
        mock_sandbox_dir=str(tmp_path / "sandbox"),
        default_bwlimit_mbps=200,
    )
    app = create_app(cfg)
    with TestClient(app) as tc:
        yield tc


def _login(client: TestClient, username: str, password: str) -> dict:
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    token = resp.json()["token"]
    return {"Authorization": f"Bearer {token}"}


def test_lldap_mock_auth_and_isolation(client: TestClient):
    # 错误密码被拒
    bad = client.post("/api/auth/login", json={"username": "mxuser1", "password": "wrong"})
    assert bad.status_code == 401

    # 普通用户登录仅能看到自己课题
    headers = _login(client, "mxuser1", "mx123456")
    sessions = client.get("/api/data/sessions", headers=headers).json()
    assert len(sessions) == 1
    assert sessions[0]["proposal_code"] == "mx202601"

    # 尝试越权读取他人 session（1002 属于 mx202602）应返回空
    other_cols = client.get("/api/data/sessions/1002/collections", headers=headers).json()
    assert other_cols == []

    # 尝试越权浏览他人目录应返回 403
    browse = client.get("/api/data/browse", headers=headers).json()
    root_path = Path(browse["allowed_roots"][0])
    other_proposal_dir = root_path.parent.parent / "mx202602"
    forbidden = client.get("/api/data/browse", params={"path": str(other_proposal_dir)}, headers=headers)
    assert forbidden.status_code == 403

    # 普通用户无权改管理员限速
    deny = client.put("/api/admin/throttle", json={"bwlimit_mbps": 100}, headers=headers)
    assert deny.status_code == 403


def test_end_to_end_preflight_copy_hash_verify_and_eject(client: TestClient):
    headers = _login(client, "mxuser1", "mx123456")

    # 1. 获取 USB 模拟硬盘
    disks = client.get("/api/usb/disks", headers=headers).json()
    assert len(disks) >= 1
    exfat_disk = next(d for d in disks if d["filesystem"] == "exfat")

    # 2. 获取 ISPyB 数据集
    sessions = client.get("/api/data/sessions", headers=headers).json()
    cols = client.get(f"/api/data/sessions/{sessions[0]['session_id']}/collections", headers=headers).json()
    assert len(cols) == 3
    first_dc = cols[0]
    source_paths = [first_dc["image_directory"], first_dc["auto_procs"][0]["output_directory"]]

    # 3. 执行拷贝前硬盘体检
    pre = client.post(
        "/api/usb/preflight",
        json={"disk_id": exfat_disk["disk_id"], "source_paths": source_paths},
        headers=headers,
    )
    assert pre.status_code == 200, pre.text
    pre_data = pre.json()
    assert pre_data["passed"] is True
    assert pre_data["total_files"] > 40

    # 4. 提交严格哈希校验的拷贝任务
    create_resp = client.post(
        "/api/tasks",
        json={
            "disk_id": exfat_disk["disk_id"],
            "proposal_code": "mx202601",
            "target_subdir": "test_run_01",
            "source_paths": source_paths,
            "verify_mode": "hash",
            "incremental": True,
        },
        headers=headers,
    )
    assert create_resp.status_code == 200, create_resp.text
    task_id = create_resp.json()["task_id"]

    # 轮询直到任务完成
    final_task = None
    for _ in range(100):
        t = client.get(f"/api/tasks/{task_id}", headers=headers).json()
        if t["status"] in ("completed", "failed", "cancelled"):
            final_task = t
            break
        time.sleep(0.05)

    assert final_task is not None
    assert final_task["status"] == "completed", final_task
    assert final_task["verify_passed"] is True
    assert final_task["report_path"] is not None
    assert Path(final_task["report_path"]).exists()

    # 5. 二次增量同步（应快速跳过已有 .cbf 文件并再次校验通过）
    inc_resp = client.post(
        "/api/tasks",
        json={
            "disk_id": exfat_disk["disk_id"],
            "proposal_code": "mx202601",
            "target_subdir": "test_run_01",
            "source_paths": source_paths,
            "verify_mode": "quick",
            "incremental": True,
        },
        headers=headers,
    )
    assert inc_resp.status_code == 200
    inc_id = inc_resp.json()["task_id"]
    for _ in range(100):
        t = client.get(f"/api/tasks/{inc_id}", headers=headers).json()
        if t["status"] in ("completed", "failed"):
            assert t["status"] == "completed"
            assert t["verify_passed"] is True
            break
        time.sleep(0.05)

    # 6. 安全弹出硬盘
    eject = client.post(f"/api/usb/disks/{exfat_disk['disk_id']}/eject", headers=headers)
    assert eject.status_code == 200
    remaining = client.get("/api/usb/disks", headers=headers).json()
    assert all(d["disk_id"] != exfat_disk["disk_id"] for d in remaining)


def test_admin_throttle_and_audit(client: TestClient):
    admin_headers = _login(client, "admin", "Admin123456!")
    res = client.put(
        "/api/admin/throttle",
        json={"bwlimit_mbps": 100, "profile_name": "standard"},
        headers=admin_headers,
    )
    assert res.status_code == 200
    assert res.json()["bwlimit_mbps"] == 100

    audit = client.get("/api/admin/audit", headers=admin_headers).json()
    assert any(ev["action"] == "update_throttle" for ev in audit)

    # 管理员可以看到全部课题的 Session
    sessions = client.get("/api/data/sessions", headers=admin_headers).json()
    assert len(sessions) == 2


def test_disk_occupancy_lock_and_bandwidth_sharing(client: TestClient):
    h1 = _login(client, "mxuser1", "mx123456")
    h2 = _login(client, "mxuser2", "mx123456")

    disks = client.get("/api/usb/disks", headers=h1).json()
    disk1 = next(d for d in disks if d["filesystem"] == "exfat")
    disk2 = next(d for d in disks if d["filesystem"] == "vfat")

    # 模拟 disk1 正在被 mxuser1 拷贝占用
    from backend.models.schemas import TaskRecord, TaskStatus, VerifyMode

    tm = client.app.state.container.task_manager
    tm._active_tasks["MOCK-RUN-1"] = TaskRecord(
        task_id="MOCK-RUN-1",
        username="mxuser1",
        proposal_code="mx202601",
        disk_id=disk1["disk_id"],
        disk_label=disk1["label"],
        target_path="/tmp/t1",
        source_paths=["/tmp/s1"],
        status=TaskStatus.RUNNING,
        verify_mode=VerifyMode.QUICK,
        bwlimit_mbps=200,
        created_at="2026-12-31T22:00:00",
    )

    # mxuser2 看到 disk1 应标记为 busy_by_other=True，且不能向其发起拷贝
    u2_disks = client.get("/api/usb/disks", headers=h2).json()
    u2_disk1 = next(d for d in u2_disks if d["disk_id"] == disk1["disk_id"])
    assert u2_disk1["busy"] is True
    assert u2_disk1["busy_by_other"] is True

    u2_browse = client.get("/api/data/browse", headers=h2).json()
    u2_src = u2_browse["entries"][0]["path"]
    blocked_pre = client.post(
        "/api/usb/preflight",
        json={"disk_id": disk1["disk_id"], "source_paths": [u2_src]},
        headers=h2,
    ).json()
    assert blocked_pre["passed"] is False

    blocked_task = client.post(
        "/api/tasks",
        json={"disk_id": disk1["disk_id"], "source_paths": [u2_src]},
        headers=h2,
    )
    assert blocked_task.status_code == 400

    # 加入第二块硬盘并发任务后，总限速 (200 MB/s) 应平分为 100 MB/s
    tm._active_tasks["MOCK-RUN-2"] = TaskRecord(
        task_id="MOCK-RUN-2",
        username="mxuser2",
        proposal_code="mx202602",
        disk_id=disk2["disk_id"],
        disk_label=disk2["label"],
        target_path="/tmp/t2",
        source_paths=["/tmp/s2"],
        status=TaskStatus.RUNNING,
        verify_mode=VerifyMode.QUICK,
        bwlimit_mbps=100,
        created_at="2026-12-31T22:00:01",
    )
    assert tm.get_effective_bwlimit_mbps() == 100


def test_usb_browse_mkdir_and_lan_tar_download(client: TestClient):
    import io
    import tarfile

    headers = _login(client, "mxuser1", "mx123456")
    disks = client.get("/api/usb/disks", headers=headers).json()
    exfat_disk = next(d for d in disks if d["filesystem"] == "exfat")

    # 1. 在移动硬盘创建嵌套目标目录并浏览
    mk1 = client.post(
        f"/api/usb/disks/{exfat_disk['disk_id']}/mkdir",
        json={"parent_subpath": "", "folder_name": "2026晶体数据"},
        headers=headers,
    )
    assert mk1.status_code == 200, mk1.text
    assert mk1.json()["subpath"] == "2026晶体数据"

    mk2 = client.post(
        f"/api/usb/disks/{exfat_disk['disk_id']}/mkdir",
        json={"parent_subpath": "2026晶体数据", "folder_name": "lyso_run1"},
        headers=headers,
    )
    assert mk2.status_code == 200, mk2.text
    assert mk2.json()["subpath"] == "2026晶体数据/lyso_run1"

    # 非法文件名拦截
    bad_mk = client.post(
        f"/api/usb/disks/{exfat_disk['disk_id']}/mkdir",
        json={"parent_subpath": "", "folder_name": "../escape"},
        headers=headers,
    )
    assert bad_mk.status_code == 400

    browsed = client.get(
        f"/api/usb/disks/{exfat_disk['disk_id']}/browse",
        params={"subpath": "2026晶体数据"},
        headers=headers,
    ).json()
    assert browsed["parent_subpath"] == ""
    assert any(f["name"] == "lyso_run1" for f in browsed["folders"])

    # 2. 测试局域网无压缩流式 .tar 下载并验证归档完整性（含 .cbf 与说明文件）
    data_browse = client.get("/api/data/browse", headers=headers).json()
    target_dir = data_browse["entries"][0]["path"]
    ticket_resp = client.post(
        "/api/data/download-ticket",
        json={"source_paths": [target_dir]},
        headers=headers,
    )
    assert ticket_resp.status_code == 200, ticket_resp.text
    dl_url = ticket_resp.json()["download_url"]

    dl_resp = client.get(dl_url)
    assert dl_resp.status_code == 200
    assert dl_resp.headers["content-type"] == "application/x-tar"

    with tarfile.open(fileobj=io.BytesIO(dl_resp.content), mode="r:") as tf:
        names = tf.getnames()
        assert any(n.endswith("beamtime_log.md") for n in names)
        assert any(n.endswith(".cbf") for n in names)

    # 一次性票据不可重复使用
    reuse = client.get(dl_url)
    assert reuse.status_code == 404


def test_live_auto_sync_new_frames_and_finalize(client: TestClient):
    import os

    headers = _login(client, "mxuser1", "mx123456")
    disks = client.get("/api/usb/disks", headers=headers).json()
    exfat_disk = next(d for d in disks if d["filesystem"] == "exfat")

    sessions = client.get("/api/data/sessions", headers=headers).json()
    cols = client.get(f"/api/data/sessions/{sessions[0]['session_id']}/collections", headers=headers).json()
    src_dir = Path(cols[0]["image_directory"])

    # 将初始文件 mtime 设为 10 秒前，避免首轮被“正在写入”保护跳过
    past = time.time() - 10
    for f in src_dir.iterdir():
        os.utime(f, (past, past))

    # 1. 启动边采边拷（自动同步）
    start = client.post(
        "/api/sync/start",
        json={
            "disk_id": exfat_disk["disk_id"],
            "proposal_code": "mx202601",
            "target_subdir": "live_sync_run",
            "source_paths": [str(src_dir)],
            "interval_seconds": 30,
        },
        headers=headers,
    )
    assert start.status_code == 200, start.text
    sync_id = start.json()["sync_id"]

    # 等待首轮同步进入 watching 状态
    for _ in range(80):
        cur = next(s for s in client.get("/api/sync", headers=headers).json() if s["sync_id"] == sync_id)
        if cur["status"] == "watching" and cur["sync_rounds"] >= 1:
            break
        time.sleep(0.05)
    assert cur["status"] == "watching"
    initial_files = cur["synced_files"]

    # 自动同步期间，其他用户应看到该硬盘为 busy_by_other=True
    h2 = _login(client, "mxuser2", "mx123456")
    u2_disk = next(d for d in client.get("/api/usb/disks", headers=h2).json() if d["disk_id"] == exfat_disk["disk_id"])
    assert u2_disk["busy_by_other"] is True

    # 2. 模拟 Pilatus 新采集到 2 帧 .cbf（已落盘）并触发立即同步
    for idx in (9001, 9002):
        nf = src_dir / f"lyso_01_{idx}.cbf"
        nf.write_bytes(b"###CBF: NEW FRAME\r\n" + b"\x11\x22" * 1024)
        os.utime(nf, (past + 2, past + 2))

    client.post(f"/api/sync/{sync_id}/trigger", headers=headers)
    for _ in range(80):
        cur = next(s for s in client.get("/api/sync", headers=headers).json() if s["sync_id"] == sync_id)
        if cur["sync_rounds"] >= 2 and cur["status"] == "watching":
            break
        time.sleep(0.05)
    assert cur["synced_files"] == initial_files + 2

    # 3. 停止并执行最终补齐校验
    client.post(f"/api/sync/{sync_id}/stop", headers=headers)
    for _ in range(80):
        cur = next(s for s in client.get("/api/sync", headers=headers).json() if s["sync_id"] == sync_id)
        if cur["status"] in ("completed", "failed"):
            break
        time.sleep(0.05)
    assert cur["status"] == "completed", cur
    assert cur["report_path"] is not None
    assert Path(cur["report_path"]).exists()

    # 停止后硬盘锁应释放
    u2_disk_after = next(d for d in client.get("/api/usb/disks", headers=h2).json() if d["disk_id"] == exfat_disk["disk_id"])
    assert u2_disk_after["busy_by_other"] is False


def test_copy_error_reports_exact_folder_and_file(client: TestClient, monkeypatch):
    import errno
    from backend.services.usb_rsync_backend import UsbRsyncBackend

    headers = _login(client, "mxuser1", "mx123456")
    disks = client.get("/api/usb/disks", headers=headers).json()
    exfat_disk = next(d for d in disks if d["filesystem"] == "exfat")

    sessions = client.get("/api/data/sessions", headers=headers).json()
    cols = client.get(f"/api/data/sessions/{sessions[0]['session_id']}/collections", headers=headers).json()
    src_dir = Path(cols[0]["image_directory"])

    # 模拟拷贝中途遇到 ENOSPC（磁盘空间已满）致命错误
    real_open = open
    fail_trigger = {"count": 0}

    def flaky_open(file, mode="r", *args, **kwargs):
        if "wb" in mode and str(file).endswith(".cbf"):
            fail_trigger["count"] += 1
            if fail_trigger["count"] == 3:
                raise OSError(errno.ENOSPC, "No space left on device")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr("builtins.open", flaky_open)

    create_resp = client.post(
        "/api/tasks",
        json={
            "disk_id": exfat_disk["disk_id"],
            "proposal_code": "mx202601",
            "target_subdir": "fail_case",
            "source_paths": [str(src_dir)],
            "verify_mode": "quick",
            "incremental": True,
        },
        headers=headers,
    )
    assert create_resp.status_code == 200
    task_id = create_resp.json()["task_id"]

    final = None
    for _ in range(80):
        t = client.get(f"/api/tasks/{task_id}", headers=headers).json()
        if t["status"] in ("completed", "failed"):
            final = t
            break
        time.sleep(0.05)

    assert final is not None
    assert final["status"] == "failed"
    assert "空间已满" in (final["error_message"] or "")
    assert final["failed_folder"] == str(src_dir)
    assert final["failed_file"].endswith(".cbf")
    assert len(final["error_items"]) == 1
    assert final["error_items"][0]["fatal"] is True


def test_windows_production_path_mapping_and_usb_parser(tmp_path: Path):
    from backend.adapters.ispyb_client import ISPyBAdapter
    from backend.adapters.usb_manager import UsbDiskManager

    # 1. 验证 Windows 生产模式下 /ramdisk/<opid> 自动映射到 Z:\<opid> 与 UNC 路径
    cfg_z = Settings(app_mode="production", ispyb_mode="mock", data_root="Z:\\")
    adapter_z = ISPyBAdapter(cfg_z)
    mapped_z = adapter_z.map_storage_path("/ramdisk/opid501620")
    assert mapped_z.replace("/", "\\") == "Z:\\opid501620"

    cfg_unc = Settings(app_mode="production", ispyb_mode="mock", data_root=r"\\10.30.61.93\ramdisk")
    adapter_unc = ISPyBAdapter(cfg_unc)
    mapped_unc = adapter_unc.map_storage_path("/ramdisk/opid1/20261231")
    assert mapped_unc.replace("/", "\\") == r"\\10.30.61.93\ramdisk\opid1\20261231"

    # 2. 验证 Windows USB JSON 解析自动排除 C: 与源数据盘 Z:
    mgr = UsbDiskManager(cfg_z)
    sample_json = (
        '[{"DriveLetter":"C","Label":"System","FileSystem":"NTFS","Size":500,"Free":100,"FriendlyName":"SSD","DiskNumber":0,"IsReadOnly":false},'
        '{"DriveLetter":"Z","Label":"ramdisk","FileSystem":"NTFS","Size":500,"Free":100,"FriendlyName":"Net","DiskNumber":9,"IsReadOnly":true}]'
    )
    assert mgr._parse_windows_usb_json(sample_json) == []





