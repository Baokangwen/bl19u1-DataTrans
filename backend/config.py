from __future__ import annotations

from pathlib import Path
from typing import Dict, List

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """全局配置，支持 .env 文件与环境变量覆盖。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # 基础运行配置
    app_mode: str = "mock"  # mock | production
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    beamline_name: str = "BL19U1"
    session_secret: str = "beamline-datatrans-dev-secret-change-in-prod"
    session_expire_minutes: int = 120

    # LLDAP 配置（对应 beamline_ldap 容器: 3890 / dc=beamline,dc=local）
    # auth_mode: auto (mock模式下用模拟账号，production下用LLDAP) | mock | lldap (强制对接真实LLDAP)
    auth_mode: str = "auto"
    lldap_host: str = "127.0.0.1"
    lldap_port: int = 3890
    lldap_use_ssl: bool = False
    lldap_base_dn: str = "dc=beamline,dc=local"
    lldap_people_ou: str = "ou=people,dc=beamline,dc=local"
    lldap_groups_ou: str = "ou=groups,dc=beamline,dc=local"
    lldap_bind_dn: str = ""
    lldap_bind_password: str = ""
    lldap_admin_groups: str = "lldap_admin,manager,localcontact,beamline_admins"

    # ISPyB 配置: auto (mock模式下模拟，production下按需配置) | mock | mysql | api
    ispyb_mode: str = "auto"
    ispyb_db_host: str = "127.0.0.1"
    ispyb_db_port: int = 3306
    ispyb_db_name: str = "pydb"
    ispyb_db_user: str = "ispyb_ro"
    ispyb_db_password: str = ""
    ispyb_api_url: str = ""
    ispyb_api_site: str = "BL19U1"

    # NFS / 存储与路径映射
    data_root: str = "/ramdisk"
    path_rewrite_map: str = ""  # 例如: /ramdisk:/mnt/ramdisk
    # 用户专属根目录模板（按优先级排列，普通用户登录直达 /ramdisk/visitor/<opid>）
    fallback_user_root_templates: str = "/ramdisk/visitor/{username},/ramdisk/{username},/ramdisk/visitor/{proposal},/ramdisk/{proposal}"

    # USB 移动硬盘与拷贝调优
    usb_mount_roots: str = "/run/media,/media,/mnt/usb"
    default_bwlimit_mbps: int = 60  # 保护 NFS 服务器默认限速 60 MB/s
    disk_free_margin_ratio: float = 0.05
    audit_db_path: str = "./data/datatrans_audit.db"
    mock_sandbox_dir: str = "./.mock_sandbox"

    @property
    def is_mock(self) -> bool:
        return self.app_mode.lower() == "mock"

    @property
    def use_real_lldap(self) -> bool:
        mode = self.auth_mode.lower()
        if mode == "lldap":
            return True
        if mode == "mock":
            return False
        return not self.is_mock

    @property
    def admin_groups_set(self) -> set[str]:
        return {g.strip().lower() for g in self.lldap_admin_groups.split(",") if g.strip()}

    @property
    def usb_mount_root_list(self) -> List[str]:
        return [p.strip() for p in self.usb_mount_roots.split(",") if p.strip()]

    @property
    def fallback_templates_list(self) -> List[str]:
        return [p.strip() for p in self.fallback_user_root_templates.split(",") if p.strip()]

    @property
    def parsed_path_rewrite_map(self) -> Dict[str, str]:
        mapping: Dict[str, str] = {}
        for item in self.path_rewrite_map.split(","):
            item = item.strip()
            if not item or ":" not in item:
                continue
            src_prefix, dst_prefix = item.split(":", 1)
            src_prefix = src_prefix.strip().rstrip("/")
            dst_prefix = dst_prefix.strip().rstrip("/")
            if src_prefix and dst_prefix:
                mapping[src_prefix] = dst_prefix
        return mapping

    @property
    def resolved_mock_sandbox(self) -> Path:
        return Path(self.mock_sandbox_dir).resolve()

    @property
    def effective_ispyb_mode(self) -> str:
        mode = self.ispyb_mode.lower()
        if mode in ("mock", "mysql", "api"):
            return mode
        return "mock" if self.is_mock else "mysql"

    @property
    def effective_data_root(self) -> Path:
        if self.is_mock:
            return (self.resolved_mock_sandbox / "ramdisk").resolve()
        return Path(self.data_root).resolve()


settings = Settings()
