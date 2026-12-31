"""独立验证真实 LLDAP 连通性与账号认证的小工具。

用法:
  python scripts/test_lldap.py --host <LLDAP_IP> --port 3890 --user <账号> --password <密码>
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.adapters.auth_lldap import LLDAPAuthAdapter
from backend.config import Settings


def main() -> int:
    parser = argparse.ArgumentParser(description="测试 BL19U1 LLDAP 认证连通性")
    parser.add_argument("--host", default="127.0.0.1", help="LLDAP 服务器 IP（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=3890, help="LLDAP LDAP 端口（默认 3890）")
    parser.add_argument("--base-dn", default="dc=beamline,dc=local", help="LDAP Base DN")
    parser.add_argument("--user", required=True, help="要测试登录的 LLDAP 用户名")
    parser.add_argument("--password", required=True, help="该用户密码")
    args = parser.parse_args()

    cfg = Settings(
        app_mode="mock",
        auth_mode="lldap",
        lldap_host=args.host,
        lldap_port=args.port,
        lldap_base_dn=args.base_dn,
        lldap_people_ou=f"ou=people,{args.base_dn}",
        lldap_groups_ou=f"ou=groups,{args.base_dn}",
    )
    adapter = LLDAPAuthAdapter(cfg)
    print(f"正在连接 LLDAP: {args.host}:{args.port} (uid={args.user},{cfg.lldap_people_ou}) ...")
    user = adapter.authenticate(args.user, args.password)
    if not user:
        print("认证失败：请检查 LLDAP IP/端口连通性、Base DN 或账号密码。")
        return 1

    print("认证成功！")
    print(f"  用户名   : {user.username}")
    print(f"  显示名   : {user.display_name}")
    print(f"  邮箱     : {user.email}")
    print(f"  所属组   : {user.groups}")
    print(f"  系统角色 : {user.role.value}")
    print(f"  候选课题 : {user.proposals}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
