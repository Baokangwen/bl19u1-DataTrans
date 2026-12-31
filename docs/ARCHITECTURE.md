# MX Beamline DataTrans — 大分子晶体学线站用户数据拷贝系统架构设计

## 1. 背景与设计目标

本系统面向 **BL19U1 大分子晶体学（MX）线站**（Pilatus 6M + MXCuBE + ISPyB + LLDAP + `/ramdisk`），借鉴 **ESRF** 的 `ESRF MX Backup Software` 与 `ESRF Data Portal` 理念，遵循 **“后台强保护、前台极简化、跨平台可平滑迁移”** 原则：

1. **登录直达本人 `opid` 目录**：用户使用 LLDAP 账号（如 `opid501620`、`opid3`）登录后，直接进入 `/ramdisk/<opid+number>`（Windows 为 `Z:\<opid+number>`），严格隔离他人目录。
2. **极简左右分栏与毫秒级浏览**：左选盘（双击进入硬盘选目录/新建文件夹），右勾文件夹（`os.scandir()` 无阻塞秒开万帧 `.cbf` 目录），文件夹最新置顶、文件正序排列。
3. **三种取数模式全覆盖**：手动**增量拷贝到 U 盘**、全自动**边采边拷（每 30 秒自动同步，等待后台自动处理结果落盘绝不误停）**、以及局域网电脑**4 线程预读流式 `.tar` 本机下载**。
4. **Windows 先行试跑 → Linux 零改动平滑迁移**：同时内置 Windows 生产模式（`BusType=USB` 识别、Shell 弹出、`Z:\` 自动映射、任务计划后台自启）与 Linux 生产模式（`ro,noatime` NFS 挂载、调优 `rsync`、`ntfs3`/`exfat`、`udisksctl` 断电）。
5. **精准报错分级与多组并发保护**：防串盘占用锁、全局总带宽自动平分、致命错误立即中断、非致命单文件记录跳过、一键断点增量续拷。

---

## 2. 系统总体架构

```mermaid
flowchart TB
    subgraph Client["前端控制台（100% 离线，零外部 CDN，可断互联网运行）"]
        UI["同步辐射分屏登录 + 极简左右分栏工作台<br/>左：U盘列表/双击建目录 · 右：我的文件夹/进度 · 管理员弹窗"]
    end

    subgraph Backend["FastAPI 核心服务（Windows 试跑 / Linux 正式工作站）"]
        Auth["认证模块<br/>LLDAP (10.30.61.223:3890)<br/>get_info=NONE 兼容 memberOf"]
        Browse["极速目录发现<br/>os.scandir() + /ramdisk/<opid> 白名单<br/>文件夹最新置顶 / .cbf 正序"]
        Guard["路径安全守卫<br/>realpath 校验 + Windows 非法字符预检"]
        Queue["任务与同步调度器<br/>单盘串行 + 硬盘占用锁 + 全局总带宽平分"]
        Stream["局域网流式下载<br/>一次性票据 + 4线程预读 PAX TAR 流"]
        Audit[("SQLite 审计与任务库")]

        subgraph Transfer["TransferBackend 传输抽象层"]
            USB["UsbRsyncBackend<br/>Linux 调优 rsync / Windows 4MB 流式拷贝<br/>边采边拷 / 报错分级 / 随盘报告 / 安全弹出"]
            Remote["远期扩展<br/>SFTP 网关 / Globus / 外网 Data Portal"]
        end
    end

    subgraph Infra["BL19U1 线站内网基础设施"]
        LLDAP["beamline_ldap (10.30.61.223:3890)"]
        ISPyBDB[("ISPyB pydb (10.30.61.230:3306)")]
        Storage["源数据存储 /ramdisk<br/>Linux: NFS ro,noatime (10.30.61.80)<br/>Windows: SMB Z:\\ (10.30.61.93)"]
        Disk["用户 USB 3.2/Type-C 移动硬盘<br/>独立供电 Hub，支持 2~3 组并发"]
    end

    UI <-->|HTTP / WebSocket| Backend
    Auth <--> LLDAP
    Browse --> Guard
    Guard --> Storage
    Queue --> Audit
    Queue --> USB
    Stream -->|4线程预读限速流| Storage
    USB -->|只读读取| Storage
    USB -->|限速顺序写入| Disk
```

---

## 3. 真实线站对接与核心工程细节

### 3.1 LLDAP 认证对接（`10.30.61.223:3890`）
- Base DN：`dc=beamline,dc=local`，用户 DN：`uid=<username>,ou=people,dc=beamline,dc=local`。
- **关键实测兼容**：`ldap3` 必须设置 `Server(..., get_info=NONE)` 与 `Connection(..., check_names=False)`，否则客户端 schema 校验会误拦 LLDAP 的 `memberOf` 扩展属性；仅请求标准字段 `["cn", "mail", "memberOf", "uid"]`。
- **角色映射**：`lldap_admin` / `Manager` / `Localcontact` 识别为管理员（可浏览全 `/ramdisk`、调限速、看审计日志）；`User` / `Industrial` 等 `opid+number` 账号严格隔离在本人目录。

### 3.2 目录定位与万帧 `.cbf` 秒开优化
- **目录白名单**：普通用户按 `FALLBACK_USER_ROOT_TEMPLATES=/ramdisk/{username},/ramdisk/{proposal}` 直达 `/ramdisk/<opid+number>`（Windows 下 `DATA_ROOT=Z:\` 自动将 `/ramdisk/<opid>` 透明映射为 `Z:\<opid>`），彻底阻断跨 `opid` 越权，也不受 ISPyB 临时维护影响。
- **毫秒级目录浏览**：使用 `os.scandir()` 直接复用 SMB/NFS 目录项元数据，去掉列目录时的子文件夹递归遍历和逐文件网络 `stat()`；文件夹按修改时间倒序排列、文件按名称正序排列；单目录超过 300 个文件时默认预览前 300 项并提供一键展开，确保进入 10,000+ 帧 Pilatus 目录 50ms 内响应。

### 3.3 双平台 USB 管理与防串盘保护
- **Linux 生产模式**：`lsblk -J` 识别 USB 盘，内核 ≥ 5.15 原生 `ntfs3` / `exfat` 驱动（`noexec,nosuid,nodev`），安全弹出执行 `sync` → `udisksctl unmount` → `udisksctl power-off`。
- **Windows 生产模式**：PowerShell `Get-Disk | Where-Object { $_.BusType -eq 'USB' }` → `Get-Partition` → `Get-Volume`，同时覆盖 U 盘与移动硬盘/SSD，自动排除 `C:` 与源盘 `Z:`，弹出调用 Windows Shell `Eject`。
- **防串盘占用锁**：任意盘正在执行拷贝或自动同步时，其他用户界面置灰标记「占用中」（不暴露占用人账号），前后端双层拦截误选与误弹出。

### 3.4 高速拷贝、边采边拷与局域网流式下载
- **Linux 调优 `rsync`**：`-rltW --inplace --no-perms --no-owner --no-group --modify-window=2 --bwlimit=<KB/s>`，禁用 `-z`（`.cbf` 已压缩），相比 FileZilla SFTP 快 2~4 倍。
- **Windows 4MB 顺序拷贝与流式 `.tar` 预读**：
  - 本地拷盘采用 4MB 块顺序读写，仅在超速累计 ≥ 50ms 时休眠（规避 Windows 15.6ms 系统定时粒度拖速）；
  - 局域网下载采用一次性票据 + **4 线程并行预读队列**（提前从 SMB 预读 16MB 以内 `.cbf` 帧，重叠网络读与 HTTP 发），零服务器临时盘、零浏览器内存暴涨。
- **全自动「边采边拷」**：
  - 每 30 秒执行一轮增量同步，自动跳过 3 秒内刚修改的未落盘帧；
  - 拷齐后实时比对源目录总数，绿色显示「当前已全部同步 · 等待新数据」，**绝不自动退出**，耐心等待后台 `fastdp / autoPROC / XDS` 处理结果落盘；
  - 用户确认全部结束后点「结束同步并校验」，执行无跳过收尾补齐、完整性校验、写入 `SYNC_REPORT_*.txt/.json` 并释放硬盘锁。

### 3.5 报错分级诊断与后台自启运维
- **精准报错**：翻译底层 `errno` 与 `rsync` 退出码，明确标出 `failed_folder`、`failed_file` 与中文原因。致命错误（盘满/掉盘/I/O 错误/只读）立即中断，非致命单文件错误记录并继续，失败卡片支持一键「继续增量续拷」。
- **WebSocket 优雅重连**：后端重启导致内存会话失效时，前端自动核验 `/api/auth/me` 并退出到登录页，不再产生 403 重连日志刷屏。
- **后台自启**：
  - Windows：`deploy/windows/install_autostart.ps1` 注册当前用户 `AtLogOn` 隐藏任务（保留 `Z:` 盘映射与 USB 弹出，日志轮转至 `logs\server.log`）；
  - Linux：`deploy/mx-datatrans.service`（`systemd`）+ `deploy/fstab.example`（`ro,noatime,nodiratime`）。
