from __future__ import annotations

import logging
from typing import Dict, List, Optional

from backend.config import Settings
from backend.models.schemas import UserInfo, UserRole

logger = logging.getLogger(__name__)


class LLDAPAuthAdapter:
    """
    LLDAP 认证适配器。
    适配 lldap/lldap:stable 默认结构：
      - 端口: 3890
      - 用户 DN: uid=<username>,ou=people,dc=beamline,dc=local
      - 组 OU:   ou=groups,dc=beamline,dc=local
    """

    # Mock 模式内置用户，方便本地开箱体验与测试
    MOCK_USERS: Dict[str, Dict] = {
        "mxuser1": {
            "password": "mx123456",
            "display_name": "张明 (课题 mx202601)",
            "email": "zhangming@institute.ac.cn",
            "groups": ["beamline_users", "mx202601"],
            "proposals": ["mx202601"],
        },
        "mxuser2": {
            "password": "mx123456",
            "display_name": "李华 (课题 mx202602)",
            "email": "lihua@univ.edu.cn",
            "groups": ["beamline_users", "mx202602"],
            "proposals": ["mx202602"],
        },
        "admin": {
            "password": "Admin123456!",
            "display_name": "BL19U1 线站管理员",
            "email": "admin@beamline.local",
            "groups": ["lldap_admin", "beamline_admins"],
            "proposals": ["mx202601", "mx202602"],
        },
    }

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def authenticate(self, username: str, password: str) -> Optional[UserInfo]:
        username = username.strip()
        if not username or not password:
            return None

        if not self.settings.use_real_lldap:
            return self._authenticate_mock(username, password)
        return self._authenticate_lldap(username, password)

    def _authenticate_mock(self, username: str, password: str) -> Optional[UserInfo]:
        record = self.MOCK_USERS.get(username)
        if not record or record["password"] != password:
            return None
        groups = list(record["groups"])
        role = self._resolve_role(groups)
        return UserInfo(
            username=username,
            display_name=record["display_name"],
            email=record["email"],
            groups=groups,
            role=role,
            proposals=list(record["proposals"]),
        )

    def _authenticate_lldap(self, username: str, password: str) -> Optional[UserInfo]:
        try:
            from ldap3 import BASE, NONE, Connection, Server
            from ldap3.utils.dn import escape_rdn
        except ImportError as exc:
            raise RuntimeError("对接真实 LLDAP 需要安装 ldap3 依赖: pip install ldap3") from exc

        safe_uid = escape_rdn(username)
        user_dn = f"uid={safe_uid},{self.settings.lldap_people_ou}"

        # LLDAP 返回 memberOf 等扩展属性时，需设 get_info=NONE + check_names=False 避免 ldap3 客户端 schema 误拦
        server = Server(
            self.settings.lldap_host,
            port=self.settings.lldap_port,
            use_ssl=self.settings.lldap_use_ssl,
            get_info=NONE,
            connect_timeout=5,
        )

        # 1. 直接以用户 DN 执行 LDAP Simple Bind 验证密码
        try:
            conn = Connection(
                server,
                user=user_dn,
                password=password,
                auto_bind=True,
                check_names=False,
                receive_timeout=5,
            )
        except Exception as exc:
            logger.warning("LLDAP bind failed for %s (%s:%s): %s", user_dn, self.settings.lldap_host, self.settings.lldap_port, exc)
            return None

        display_name = username
        email: Optional[str] = None
        groups: List[str] = []

        try:
            # 2. 直接读取用户自身 DN 属性（LLDAP 标准字段：cn, mail, memberOf, uid）
            conn.search(
                search_base=user_dn,
                search_filter="(objectClass=*)",
                search_scope=BASE,
                attributes=["cn", "mail", "memberOf", "uid"],
            )
            if conn.entries:
                entry = conn.entries[0]
                if "cn" in entry and entry.cn.value:
                    display_name = str(entry.cn.value)
                if "mail" in entry and entry.mail.value:
                    email = str(entry.mail.value)
                if "memberOf" in entry and entry.memberOf.values:
                    for group_dn in entry.memberOf.values:
                        cn = self._extract_cn(str(group_dn))
                        if cn:
                            groups.append(cn)

            # 3. 若仍未获取到组且配置了服务账号，则用服务账号反查 ou=groups
            if not groups and self.settings.lldap_bind_dn and self.settings.lldap_bind_password:
                try:
                    svc = Connection(
                        server,
                        user=self.settings.lldap_bind_dn,
                        password=self.settings.lldap_bind_password,
                        auto_bind=True,
                        check_names=False,
                        receive_timeout=5,
                    )
                    svc.search(
                        search_base=self.settings.lldap_groups_ou,
                        search_filter=f"(|(member={user_dn})(uniqueMember={user_dn}))",
                        attributes=["cn"],
                    )
                    for entry in svc.entries:
                        if "cn" in entry and entry.cn.value:
                            groups.append(str(entry.cn.value))
                    svc.unbind()
                except Exception as exc:
                    logger.warning("LLDAP service group lookup warning: %s", exc)
        except Exception as exc:
            logger.warning("LLDAP attribute lookup warning for %s: %s", username, exc)
        finally:
            conn.unbind()

        role = self._resolve_role(groups)
        if username.lower() == "admin":
            role = UserRole.ADMIN
        proposals = self._extract_proposals(username, groups)
        return UserInfo(
            username=username,
            display_name=display_name,
            email=email,
            groups=sorted(set(groups)),
            role=role,
            proposals=proposals,
        )

    def _resolve_role(self, groups: List[str]) -> UserRole:
        lower_groups = {g.lower() for g in groups}
        if lower_groups & self.settings.admin_groups_set:
            return UserRole.ADMIN
        return UserRole.USER

    @staticmethod
    def _extract_cn(dn: str) -> Optional[str]:
        for part in dn.split(","):
            part = part.strip()
            if part.lower().startswith("cn="):
                return part[3:].strip()
        return None

    @staticmethod
    def _extract_proposals(username: str, groups: List[str]) -> List[str]:
        """从用户组或用户名推断候选课题号（过滤通用角色组名，保留课题号与用户名）。"""
        role_groups = {
            "lldap_admin",
            "lldap_strict_readonly",
            "lldap_password_manager",
            "lldap_user",
            "beamline_admins",
            "beamline_users",
            "beamline",
            "user",
            "manager",
            "localcontact",
            "industrial",
            "ssrf",
            "webservice",
        }
        candidates = [username]
        for grp in groups:
            if grp.lower() not in role_groups:
                candidates.append(grp)
        return list(dict.fromkeys(candidates))
