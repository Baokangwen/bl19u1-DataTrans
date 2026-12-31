from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from backend.adapters.auth_lldap import LLDAPAuthAdapter
from backend.adapters.ispyb_client import ISPyBAdapter
from backend.adapters.usb_manager import UsbDiskManager
from backend.api import auth, data, tasks, usb
from backend.api.deps import AppContainer
from backend.config import Settings, settings as default_settings
from backend.db.audit_db import AuditDatabase
from backend.services.task_manager import SessionStore, TaskManager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)


def create_app(custom_settings: Optional[Settings] = None) -> FastAPI:
    cfg = custom_settings or default_settings

    audit_db = AuditDatabase(cfg.audit_db_path)
    auth_adapter = LLDAPAuthAdapter(cfg)
    ispyb_adapter = ISPyBAdapter(cfg)
    usb_manager = UsbDiskManager(cfg)
    session_store = SessionStore(expire_minutes=cfg.session_expire_minutes)
    task_manager = TaskManager(cfg, audit_db, usb_manager)

    container = AppContainer(
        settings=cfg,
        audit_db=audit_db,
        auth_adapter=auth_adapter,
        ispyb_adapter=ispyb_adapter,
        usb_manager=usb_manager,
        session_store=session_store,
        task_manager=task_manager,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        loop = asyncio.get_running_loop()
        app.state.container.task_manager.bind_event_loop(loop)
        yield

    app = FastAPI(
        title=f"MX Beamline DataTrans ({cfg.beamline_name})",
        description="大分子晶体学线站用户数据拷贝与管理平台（借鉴 ESRF MX Backup & Data Portal）",
        version="1.0.0",
        lifespan=lifespan,
    )
    app.state.container = container

    # 注册 API 路由
    app.include_router(auth.router)
    app.include_router(data.router)
    app.include_router(usb.router)
    app.include_router(tasks.router)

    @app.get("/api/health")
    def health() -> dict:
        return {
            "status": "ok",
            "beamline": cfg.beamline_name,
            "mode": cfg.app_mode,
            "auth_mode": "lldap" if cfg.use_real_lldap else "mock",
        }

    # 托管零 CDN 依赖的内网静态前端
    frontend_dir = Path(__file__).resolve().parent.parent / "frontend"
    if frontend_dir.exists():
        app.mount("/static", StaticFiles(directory=str(frontend_dir)), name="static")

        @app.get("/", include_in_schema=False)
        def serve_index() -> FileResponse:
            return FileResponse(str(frontend_dir / "index.html"))

    return app


app = create_app()
