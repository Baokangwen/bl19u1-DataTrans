# MX Beamline DataTrans — 大分子晶体学线站用户数据拷贝系统架构设计

## 1. 背景与设计目标

本系统面向大分子晶体学（MX）线站（BL19U1 / MXCuBE + Pilatus 6M + ISPyB + LLDAP + NFS `/ramdisk`），借鉴 **ESRF** 的 `ESRF MX Backup Software` 与 `ESRF Data Portal` 理念，遵循 **“后台强保护、前台极简化”** 原则：

1. **现场拷盘极简直观**：用户用 LLDAP 账号登录后仅看到本人课题文件夹，左右分栏操作（左选盘/双击选目标目录，右勾文件夹），一键拷贝、自动校验、一键安全弹出。
2. **双同步 + 局域网直下全覆盖**：支持**手动增量拷贝**、**全自动边采边拷（每 30 秒增量同步）**以及**局域网浏览器流式 `.tar` 本机下载**。
3. **适配 Pilatus 6M 海量 `.cbf` 与单机 NFS**：只读挂载 `/ramdisk`、单硬盘串行队列、全局总带宽自动平分、多组并发防串盘占用锁、针对 `.cbf` 调优的 `rsync` 参数（速度通常较 FileZilla SFTP 快 2~4 倍）。
4. **精准报错定位与断点续拷**：异常分级（致命错误立即中断，非致命单文件记录跳过），界面精准呈现出错文件夹、出错文件与中文诊断，支持一键继续增量续拷。
5. **面向远期远程 Data Portal 平滑演进**：核心传输抽象为 `TransferBackend`，认证、权限白名单、流式下载与审计层均已就绪。

---

## 2. 系统总体架构

```mermaid
flowchart TB
    subgraph Client["前端控制台（零外部 CDN，100% 内网离线）"]
        UI["同步辐射分屏登录 + 极简左右分栏工作台<br/>左：U盘列表/双击建目录 · 右：我的文件夹/进度 · 管理员弹窗"]
    end

    subgraph Backend["FastAPI 核心服务（独立 Linux 拷贝工作站）"]
        Auth["认证模块<br/>LLDAP (Port 3890)<br/>dc=beamline,dc=local"]
        ISPyB["数据发现层<br/>ISPyB (MySQL只读/API) + 课题白名单"]
        Guard["路径安全守卫<br/>realpath 校验 + 非法文件名检测"]
        Queue["任务与同步调度器<br/>单盘串行 + 硬盘占用锁 + 全局总带宽平分"]
        Stream["局域网流式下载<br/>一次性票据 + 无压缩 PAX TAR 流"]
        Audit[("SQLite 审计与任务库")]

        subgraph Transfer["TransferBackend 传输抽象层"]
            USB["UsbRsyncBackend<br/>增量拷贝 / 边采边拷 / 报错分级 / 校验报告 / 安全弹出"]
            Remote["远期扩展<br/>SFTP 网关 / Globus / 外网 Portal"]
        end
    end

    subgraph Infra["线站基础设施"]
        LLDAP["beamline_ldap (LLDAP:3890)"]
        ISPyBDB[("ISPyB DB / API")]
        NFS["NFS 数据服务器<br/>10.30.61.80:/ramdisk<br/>(ro,noatime,nodiratime)"]
        Disk["用户 USB 3.2/Type-C 移动硬盘<br/>(ntfs3 / exfat, noexec)"]
    end

    UI <-->|HTTP / WebSocket| Backend
    Auth <--> LLDAP
    ISPyB <--> ISPyBDB
    Guard --> NFS
    Queue --> Audit
    Queue --> USB
    Stream -->|只读限速流| NFS
    USB -->|只读读取| NFS
    USB -->|限速顺序写入| Disk
```

---

## 3. 核心机制与工程实现细节

### 3.1 LLDAP 认证与课题权限隔离
- 对接 `beamline_ldap` 容器：端口 `3890`，Base DN 为 `dc=beamline,dc=local`，用户 DN 为 `uid=<username>,ou=people,dc=beamline,dc=local`。
- 登录成功后，后端结合 **ISPyB**（`BLSession` / `DataCollection.imageDirectory`）及兜底目录模板生成当前用户的**路径白名单**。
- 所有目录浏览、拷贝、自动同步、本机下载请求均通过 `ensure_path_allowed()` 执行 `Path.resolve()` 前缀校验，从根源阻断跨课题越权和 `../` 目录穿越。

### 3.2 移动硬盘管理、目录浏览与防串盘保护
- **识别与体检**：Linux 下通过 `lsblk -J` 识别外接可移动磁盘、文件系统与只读状态；发起拷贝前后台静默体检（空间余量 ≥5%、可写性、FAT32 4GB 单文件上限、Windows 非法字符），正常直接开拷，仅异常时弹窗拦截。
- **硬盘目录浏览与新建文件夹**：提供 `GET /api/usb/disks/{disk_id}/browse` 与 `POST /api/usb/disks/{disk_id}/mkdir`，用户双击硬盘卡片即可进入子目录或新建文件夹；默认未指定时自动创建 `BL19U1_<课题>_<日期>` 避免拷乱根目录。
- **防串盘占用锁（2~3 组并发核心保护）**：当某块硬盘存在运行中的拷贝任务或自动同步任务时，其他用户接口返回 `busy_by_other=True`（隐藏占用者用户名），前端置灰禁止选中，后端拦截写入与误弹出。
- **安全弹出**：后台校验该盘无活跃任务后，依次执行 `sync` → `udisksctl unmount` → `udisksctl power-off`。

### 3.3 Pilatus 6M 拷贝、边采边拷与 NFS 保护
- **备份机只读挂载（`/etc/fstab`）**：
  ```fstab
  10.30.61.80:/ramdisk  /ramdisk  nfs  ro,noatime,nodiratime,rsize=1048576,wsize=1048576,hard,timeo=600,retrans=2,_netdev  0 0
  ```
- **调优 `rsync` 参数**：`-rltW --inplace --no-perms --no-owner --no-group --modify-window=2 --bwlimit=<KB/s>`，禁用 `-z`（`.cbf` 已自带压缩），相比 FileZilla SFTP 省去数万次文件级握手与 SSH 加密开销。
- **全局总带宽自动平分**：管理员设置全局总限速（默认 60 MB/s 采数保护模式），`N` 块盘同时拷贝/同步时每路自动分配 `max(10, 总限速 // N)` MB/s。
- **全自动「边采边拷」**：
  - 后台守护线程每 30 秒执行一轮增量同步，自动跳过 `mtime` 在 3 秒内的未落盘 `.cbf` 文件；
  - 支持「立即同步一次」与「停止并最终补齐」（收尾轮不再跳过，做完整性校验并写入 `SYNC_REPORT_*.txt/.json`，随后释放硬盘占用锁）。
- **局域网本机流式 `.tar` 下载**：
  - 两步式安全下载：`POST /api/data/download-ticket` 校验权限签发 5 分钟一次性票据 → `GET /api/data/download/{ticket}` 浏览器原生下载落盘；
  - 零临时文件、无压缩 PAX `.tar` 流（支持中文路径），同时受全局 NFS 保护限速约束。

### 3.4 精准报错分级与断点续拷
- `diagnose_os_error()` 与 `diagnose_rsync_error()` 将底层 `errno` 与 `rsync` 错误码翻译为中文原因，并精准提取 `failed_folder`、`failed_file` 与结构化 `error_items`：
  - **致命错误（立即中断）**：`ENOSPC`/rsync 11（硬盘满）、`EIO`/`ENODEV`/rsync 12/30（掉盘/I/O 错误）、`EROFS`（硬盘变只读）、`EFBIG`（单文件超限）。
  - **非致命单文件错误（记录并继续）**：`EACCES`（单文件无权限）、`ENOENT`/rsync 24（采数临时文件消失）。
- 失败任务支持一键 **「继续增量续拷」**，跳过已拷 `.cbf` 从断点续传；所有报错明细均持久化至 SQLite 审计库。
