"""独立验证真实 ISPyB MySQL 只读查询连通性与课题数据映射。

用法:
  python scripts/test_ispyb.py --user opid501620
  （自动从当前目录 .env 读取 ISPYB_DB_* 配置，也可通过命令行覆盖）
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.adapters.ispyb_client import ISPyBAdapter
from backend.config import Settings
from backend.models.schemas import UserInfo, UserRole


def main() -> int:
    parser = argparse.ArgumentParser(description="只读验证 BL19U1 ISPyB 数据库对接")
    parser.add_argument("--user", default="opid501620", help="要测试查询的用户名/课题号（例如 opid501620 或 admin）")
    parser.add_argument("--role", default="user", choices=["user", "admin"], help="测试角色")
    args = parser.parse_args()

    cfg = Settings(ispyb_mode="mysql")
    adapter = ISPyBAdapter(cfg)
    user = UserInfo(
        username=args.user,
        display_name=args.user,
        role=UserRole(args.role),
        proposals=[args.user],
    )
    print(f"正在只读查询 ISPyB: {cfg.ispyb_db_host}:{cfg.ispyb_db_port}/{cfg.ispyb_db_name} (user={args.user}) ...")
    sessions = adapter.get_sessions_for_user(user)
    print(f"查到机时 Session 数量: {len(sessions)}")
    for s in sessions[:5]:
        print(f"  - Session #{s.session_id} | [{s.proposal_code}] {s.beamline_name} | {s.start_date} | 采集数={s.collection_count} | 根目录={s.root_directories}")
    if sessions:
        cols = adapter.get_collections_for_session(user, sessions[0].session_id)
        print(f"\n最近一次 Session (#{sessions[0].session_id}) 采集记录前 5 条 (共 {len(cols)} 条):")
        for dc in cols[:5]:
            print(f"  - DC #{dc.collection_id} | {dc.sample_name} | {dc.number_of_images}帧 | {dc.image_directory}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
