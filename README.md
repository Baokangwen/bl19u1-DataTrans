# MX Beamline DataTrans — 大分子晶体学线站用户数据拷贝系统

借鉴 **ESRF MX Backup Software & Data Portal** 理念，专为 **Pilatus 6M + NFS (`/ramdisk`) + LLDAP + ISPyB + MXCuBE** 环境设计的极简、高可靠线站用户数据拷贝系统。

## 核心特性

- **同步辐射分屏登录 + LLDAP 统一认证**：直接对接 `lldap/lldap:stable`（端口 `3890`，`dc=beamline,dc=local`），登录后仅展示本人课题数据，彻底隔离他人目录。
- **极简左右分栏工作台（一看就懂）**：
  - **左栏（移动硬盘 / U 盘）**：自动识别外接硬盘与容量，**双击硬盘卡片**即可进入硬盘浏览子目录或**新建文件夹**（默认按 `BL19U1_课题_日期` 自动建目录，也可指定子目录或根目录）。
  - **右栏（我的实验数据）**：直接展示当前用户有权限的数据文件夹（后端结合 ISPyB 采集路径与用户根目录自动聚合白名单，解决 MXCuBE 路径不固定问题）。
- **三种取数方式，覆盖全部场景**：
  1. **增量拷贝到 U 盘**：基于调优 `rsync`（`-rltW --inplace --modify-window=2`，禁用 `-z`），自动跳过已拷 `.cbf` 文件，支持 **「再次增量补齐」**。
  2. **边采边拷（自动同步）**：每 30 秒后台自动增量同步新增数据，自动跳过 3 秒内刚修改的未落盘帧；支持 **「立即同步一次」** 和 **「停止并最终补齐」**（自动校验并生成随盘交付报告 `SYNC_REPORT_*.txt`）。
  3. **下载到本机 (`.tar`)**：局域网其他电脑登录网页即可通过一次性票据进行**无压缩流式 PAX `.tar`** 极速下载（不占服务器临时空间、不吃浏览器内存）。
- **多组并发与安全保护（适合 2~3 组同时拷盘）**：
  - **防串盘占用锁**：某块硬盘正在拷贝或自动同步时，其他用户界面自动置灰标记「占用中」且禁止选择或误弹出（不泄露占用人账号）。
  - **全局总带宽自动平分**：管理员可在右上角「管理设置」调整全局限速（60 / 100 / 200 MB/s），多组同时拷盘自动平分带宽，保护 `/ramdisk` 单机 NFS 不影响 Pilatus 6M 采数。
  - **精准报错定位与断点续拷**：精确指出**出错文件夹**、**出错文件名**及中文原因（空间满/掉盘/I/O 错误/只读/无权限），致命错误立即中断、非致命单文件记录跳过，支持一键 **「继续增量续拷」**。
  - **随盘报告 & 一键安全弹出**：自动生成 `COPY_REPORT_*.txt` / `SYNC_REPORT_*.txt`，后台执行 `sync + udisksctl unmount + power-off` 后提示安全拔盘。
- **100% 离线内网运行**：前端零外部 CDN 依赖，直接由 FastAPI 托管。

---

## 快速本地体验（默认 Mock 模拟模式，Windows / Linux 均可运行）

```bash
# 1. 创建虚拟环境并安装依赖
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# Linux / macOS:
# source .venv/bin/activate

pip install -r requirements.txt

# 2. 启动服务（局域网其他电脑可通过 http://<本机IP>:8000 访问）
uvicorn backend.main:app --host 0.0.0.0 --port 8000 --reload
```

浏览器打开：`http://127.0.0.1:8000`

### Mock 模式内置测试账号
| 用户名 | 密码 | 角色 | 说明 |
| :--- | :--- | :--- | :--- |
| `mxuser1` | `mx123456` | 普通用户 | 课题 `mx202601`，含 3 组模拟 Pilatus 6M `.cbf` 数据集与自动处理结果 |
| `mxuser2` | `mx123456` | 普通用户 | 课题 `mx202602`，用于测试跨课题隔离与多组并发硬盘占用锁 |
| `admin` | `Admin123456!` | 线站管理员 | 右上角「管理设置」可调全局 NFS 保护限速与查看全员审计日志 |

---

## 生产环境部署（CentOS / Ubuntu Linux 拷贝工作站）

### 1. 只读挂载 NFS 数据服务器
参考 [deploy/fstab.example](deploy/fstab.example)，在拷贝工作站上以**只读**方式挂载 `/ramdisk`：
```bash
sudo mkdir -p /ramdisk
sudo mount -t nfs -o ro,noatime,nodiratime,rsize=1048576,wsize=1048576 10.30.61.80:/ramdisk /ramdisk
```

### 2. 配置环境变量
复制 [.env.example](.env.example) 为 `.env` 并修改生产参数：
- `APP_MODE=production`
- `LLDAP_HOST=<LLDAP服务器IP>`、`LLDAP_PORT=3890`、`LLDAP_BASE_DN=dc=beamline,dc=local`
- `ISPYB_MODE=mysql`（或 `api`）并配置只读数据库账号或 API 地址
- `DATA_ROOT=/ramdisk`

### 3. 启动方式（二选一）
- **systemd 托管（推荐，直接调用宿主机 `udisksctl` 安全弹出）**：参考 [deploy/mx-datatrans.service](deploy/mx-datatrans.service)
- **Docker Compose 部署**：参考 [deploy/docker-compose.yml](deploy/docker-compose.yml)

---

## 文档与测试

- 架构设计文档：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- Word 版用户与管理员操作手册：[docs/BL19U1_MX_DataTrans_操作手册.docx](docs/BL19U1_MX_DataTrans_操作手册.docx)
- 运行自动化测试：
```bash
pytest -v
```
