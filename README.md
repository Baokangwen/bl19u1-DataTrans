# MX Beamline DataTrans — 大分子晶体学线站用户数据拷贝系统

借鉴 **ESRF MX Backup Software & Data Portal** 理念，专为 **BL19U1（Pilatus 6M + `/ramdisk` + LLDAP + ISPyB + MXCuBE）** 设计的极简、高可靠线站用户数据拷贝系统，**同时支持 Windows 与 Linux 拷贝工作站生产部署**。

## 核心特性

- **同步辐射分屏登录 + 真实 LLDAP 统一认证**：
  - 直接对接 `lldap/lldap:stable`（LDAP 端口 `3890`，Base DN `dc=beamline,dc=local`）；
  - 自动识别 `lldap_admin / Manager / Localcontact` 为管理员、`User / Industrial` 等 `opid+number` 为普通用户；
  - 普通用户登录后**直达本人专属目录 `/ramdisk/<opid+number>`**（Windows 映射盘 `Z:\<opid+number>`），严格隔离，彻底看不到他人数据。
- **极简左右分栏工作台（一看就懂）**：
  - **左栏（移动硬盘 / U 盘）**：自动识别所有外接 USB 盘（Linux 走 `lsblk + udisksctl`，Windows 按 `BusType=USB` 识别 U 盘与移动硬盘并自动屏蔽 `C:` 与源数据盘 `Z:`）；**双击硬盘卡片**即可浏览子目录或**新建文件夹**（未指定时默认自动创建 `BL19U1_课题_日期`）。
  - **右栏（我的实验数据）**：底层采用 **`os.scandir()`** 秒开大目录（零递归阻塞），文件夹按**最新修改时间倒序**置顶、`.cbf` 文件按文件名**正序排列**（`00001.cbf → 10319.cbf`），万帧目录默认流畅预览前 300 项并支持一键展开。
- **三种取数方式，覆盖全部场景**：
  1. **增量拷贝到 U 盘**：Linux 下调用调优 `rsync`（`-rltW --inplace --modify-window=2`，禁用 `-z`），Windows 下采用 4MB 大块顺序读写；自动跳过已拷 `.cbf`，完成后提供一键 **「再次增量补齐」**。
  2. **边采边拷（自动同步）**：每 30 秒后台自动增量同步新增数据，自动跳过 3 秒内刚修改的未写完帧；拷齐后绿色显示 **「当前已全部同步 · 等待新数据」** 且**绝不自动停止**（安心等待后台 `fastdp / autoPROC / XDS` 处理结果落盘），实验全部结束后点 **「结束同步并校验」** 生成 `SYNC_REPORT_*.txt` 并解锁安全弹出。
  3. **下载到本机 (`.tar`)**：局域网电脑通过一次性票据进行**4 线程预读 + 无压缩流式 PAX `.tar`** 直传（不占服务器临时空间、不吃浏览器内存）。
- **多组并发与安全保护（适合 2~3 组同时拷盘）**：
  - **防串盘占用锁**：某盘正在拷贝或同步时，其他用户界面自动置灰标红「占用中」且禁止选择或误弹出（隐藏占用者账号）。
  - **全局总带宽自动平分**：管理员可在右上角「管理设置」切换限速（60 / 100 / 200 MB/s），多组同时拷盘自动平分带宽，保护 `/ramdisk` 不影响采数。
  - **精准报错定位与断点续拷**：精确展示**出错文件夹**、**出错文件名**及中文诊断原因，致命错误立即中断、非致命单文件记录跳过，支持一键 **「继续增量续拷」**。
- **100% 离线内网运行**：前端零外部 CDN，配置完依赖后**可彻底断开互联网**，仅保留线站内网即可长期稳定运行。

---

## 快速本地开发 / 演示（Mock 模拟模式）

需要 **Python 3.9+**（推荐 3.10 / 3.11）：

```bash
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# Linux: source .venv/bin/activate
pip install -r requirements.txt

uvicorn backend.main:app --host 0.0.0.0 --port 8000 --reload
```

浏览器打开：`http://127.0.0.1:8000`

---

## 生产部署方案一：Windows 拷贝工作站（当前试运行）

适用于已将 `\\10.30.61.93\ramdisk` 映射为 `Z:` 盘的 Windows 10/11 拷贝机：

1. 安装 **Python 3.11**（如原机为 Python 3.6 可并存安装）并创建虚拟环境：
   ```powershell
   git clone https://github.com/Baokangwen/bl19u1-DataTrans.git
   cd bl19u1-DataTrans
   & "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe" -m venv .venv
   .\.venv\Scripts\pip.exe install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
   ```
2. 复制 [.env.example](.env.example) 为 `.env` 并设置生产参数：
   - `APP_MODE=production`、`AUTH_MODE=lldap`、`ISPYB_MODE=mysql`
   - `LLDAP_HOST=10.30.61.223`、`LLDAP_PORT=3890`、`LLDAP_BASE_DN=dc=beamline,dc=local`
   - `ISPYB_DB_HOST=10.30.61.230`、`ISPYB_DB_NAME=pydb`（建议使用仅 `SELECT` 权限的只读账号）
   - `DATA_ROOT=Z:\`（或 `\\10.30.61.93\ramdisk`）
   - `FALLBACK_USER_ROOT_TEMPLATES=/ramdisk/{username},/ramdisk/{proposal}`
3. **一键配置后台静默运行 + 开机自启**（无黑框、保留 `Z:` 盘访问与 USB 安全弹出，日志输出到 `logs\server.log`）：
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\deploy\windows\install_autostart.ps1
   ```
   - 更新代码后重启：`git pull` + `powershell -ExecutionPolicy Bypass -File .\deploy\windows\restart_service.ps1`
   - 停止并卸载自启：`powershell -ExecutionPolicy Bypass -File .\deploy\windows\stop_and_uninstall.ps1`
4. **Windows 优化建议**：将 `Z:\` 与外接盘加入 Windows Defender 排除项；电源计划设为永不休眠；放行防火墙 8000 端口。

---

## 生产部署方案二：Linux 拷贝工作站（推荐长期正式方案）

推荐 **Ubuntu 22.04 / 24.04 LTS** 或 **Rocky Linux 9**（内核 ≥ 5.15，原生支持高速内核态 `ntfs3` 与 `exfat`）：

1. 按 [deploy/fstab.example](deploy/fstab.example) **只读挂载** `/ramdisk`：
   ```bash
   sudo mkdir -p /ramdisk
   sudo mount -t nfs -o ro,noatime,nodiratime,rsize=1048576,wsize=1048576 10.30.61.80:/ramdisk /ramdisk
   ```
2. 拉取本仓库，直接复用 Windows 调好的 `.env`，仅将 `DATA_ROOT=Z:\` 改为 **`DATA_ROOT=/ramdisk`**（可将 `data/datatrans_audit.db` 一并迁入保留审计记录）。
3. 使用 [deploy/mx-datatrans.service](deploy/mx-datatrans.service)（推荐，原生调用 `rsync` 与 `udisksctl` 安全断电）或 [deploy/docker-compose.yml](deploy/docker-compose.yml) 托管开机自启。

---

## 联调工具、文档与测试

- LLDAP 连通性验证：`python scripts/test_lldap.py --host 10.30.61.223 --port 3890 --user <账号> --password "<密码>"`
- ISPyB 只读验证：`python scripts/test_ispyb.py --user opid501620`
- 架构设计文档：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- 带图 Word 操作手册：[docs/BL19U1_MX_DataTrans_操作手册.docx](docs/BL19U1_MX_DataTrans_操作手册.docx)
- 自动化测试：`pytest -v`（全部 8 项端到端测试）
