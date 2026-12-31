(() => {
  const state = {
    token: sessionStorage.getItem("mx_token") || "",
    user: null,
    appMode: "mock",
    beamlineName: "BL19U1",
    disks: [],
    selectedDiskId: "",
    // key: disk_id -> "" (默认自动建目录) | "." (硬盘根目录) | "sub/dir" (指定子目录)
    diskTargetSubdirs: new Map(),
    usbPickerData: null,
    browseData: null,
    selectedItems: new Map(), // path -> { path, name, size_bytes }
    tasks: [],
    syncs: [],
    ws: null,
  };

  const $ = (id) => document.getElementById(id);

  function fmtBytes(bytes) {
    if (!bytes || bytes <= 0) return "0 B";
    const units = ["B", "KB", "MB", "GB", "TB"];
    let val = bytes;
    let idx = 0;
    while (val >= 1024 && idx < units.length - 1) {
      val /= 1024;
      idx++;
    }
    return `${val.toFixed(idx === 0 ? 0 : 1)} ${units[idx]}`;
  }

  function fmtEta(sec) {
    if (sec === null || sec === undefined) return "--";
    if (sec <= 0) return "即将完成";
    const m = Math.floor(sec / 60);
    const s = sec % 60;
    return m > 0 ? `${m}分${s}秒` : `${s}秒`;
  }

  function showToast(msg, type = "info") {
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = msg;
    $("toast-container").appendChild(el);
    setTimeout(() => el.remove(), 3800);
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  async function api(url, options = {}) {
    const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
    if (state.token) {
      headers["Authorization"] = `Bearer ${state.token}`;
    }
    const resp = await fetch(url, { ...options, headers });
    if (resp.status === 401) {
      logoutLocal();
      throw new Error("登录已过期，请重新登录");
    }
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.detail || `操作失败 (${resp.status})`);
    }
    return data;
  }

  // ==================== 初始化与登录 ====================
  async function init() {
    bindEvents();
    try {
      const health = await fetch("/api/health").then((r) => r.json());
      state.appMode = health.mode || "mock";
      state.beamlineName = health.beamline || "BL19U1";
      $("login-beamline-label").textContent = `${state.beamlineName} · SYNCHROTRON MX`;
      if (health.auth_mode === "mock") {
        $("mock-hint").classList.remove("hidden");
      } else {
        $("mock-hint").classList.add("hidden");
      }
    } catch (_) {}

    if (state.token) {
      try {
        state.user = await api("/api/auth/me");
        enterWorkspace();
      } catch (_) {
        logoutLocal();
      }
    }
  }

  function bindEvents() {
    document.querySelectorAll("[data-fill-user]").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("username").value = btn.dataset.fillUser;
        $("password").value = btn.dataset.fillPass;
      });
    });

    $("toggle-pass-btn").addEventListener("click", () => {
      const pwd = $("password");
      const showing = pwd.type === "text";
      pwd.type = showing ? "password" : "text";
      $("toggle-pass-btn").textContent = showing ? "显示" : "隐藏";
    });

    $("login-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const errBox = $("login-error");
      errBox.classList.add("hidden");
      $("login-btn").disabled = true;
      try {
        const res = await fetch("/api/auth/login", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            username: $("username").value.trim(),
            password: $("password").value,
          }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "账号或密码错误");
        state.token = data.token;
        state.user = data.user;
        state.appMode = data.app_mode;
        state.beamlineName = data.beamline_name;
        sessionStorage.setItem("mx_token", state.token);
        enterWorkspace();
      } catch (err) {
        errBox.textContent = err.message;
        errBox.classList.remove("hidden");
      } finally {
        $("login-btn").disabled = false;
      }
    });

    $("logout-btn").addEventListener("click", async () => {
      try {
        await api("/api/auth/logout", { method: "POST" });
      } catch (_) {}
      logoutLocal();
    });

    // U 盘操作
    $("refresh-disks-btn").addEventListener("click", loadDisks);
    $("reconnect-mock-btn").addEventListener("click", async () => {
      await api("/api/usb/mock/reconnect", { method: "POST" });
      showToast("已重新插入模拟 U 盘", "success");
      await loadDisks();
    });

    // 文件夹浏览
    $("browse-up-btn").addEventListener("click", () => {
      if (state.browseData && state.browseData.parent_path) {
        loadDirectory(state.browseData.parent_path);
      }
    });
    $("allowed-root-select").addEventListener("change", (e) => {
      if (e.target.value) loadDirectory(e.target.value);
    });
    $("browse-refresh-btn").addEventListener("click", () => {
      loadDirectory(state.browseData ? state.browseData.current_path : null);
    });

    $("clear-sel-btn").addEventListener("click", () => {
      state.selectedItems.clear();
      renderDirectory();
      updateActionBar();
    });

    // 一键增量拷贝 / 边采边拷自动同步 / 本机流式下载
    $("start-copy-btn").addEventListener("click", startCopyFlow);
    $("start-autosync-btn").addEventListener("click", startAutoSyncFlow);
    $("direct-download-btn").addEventListener("click", startDirectDownload);

    // 移动硬盘目标文件夹选择与新建弹窗（双击硬盘触发）
    $("close-usb-picker-btn").addEventListener("click", closeUsbFolderPicker);
    $("cancel-usb-picker-btn").addEventListener("click", closeUsbFolderPicker);
    $("usb-up-btn").addEventListener("click", () => {
      if (state.usbPickerData && state.usbPickerData.parent_subpath !== null) {
        loadUsbFolders(state.usbPickerData.disk_id, state.usbPickerData.parent_subpath);
      }
    });
    $("usb-mkdir-btn").addEventListener("click", createUsbFolder);
    $("usb-new-folder-input").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        createUsbFolder();
      }
    });
    $("confirm-usb-folder-btn").addEventListener("click", () => {
      if (!state.usbPickerData) return;
      const chosen = state.usbPickerData.current_subpath || ".";
      state.diskTargetSubdirs.set(state.usbPickerData.disk_id, chosen);
      updateUsbTargetBar();
      closeUsbFolderPicker();
      showToast(
        chosen === "." ? "已设定拷贝到移动硬盘根目录" : `已设定拷贝到文件夹：/${chosen}`,
        "success"
      );
    });
    $("usb-reset-default-btn").addEventListener("click", () => {
      if (!state.usbPickerData) return;
      state.diskTargetSubdirs.delete(state.usbPickerData.disk_id);
      updateUsbTargetBar();
      closeUsbFolderPicker();
      showToast("已恢复为自动按课题与日期创建文件夹");
    });

    // 错误弹窗关闭
    $("close-error-btn").addEventListener("click", () => $("error-modal").classList.add("hidden"));
    $("ok-error-btn").addEventListener("click", () => $("error-modal").classList.add("hidden"));

    // 管理员设置弹窗
    $("open-admin-btn").addEventListener("click", async () => {
      $("admin-modal").classList.remove("hidden");
      await loadAdminPanel();
    });
    $("close-admin-btn").addEventListener("click", () => $("admin-modal").classList.add("hidden"));

    document.querySelectorAll(".throttle-preset").forEach((btn) => {
      btn.addEventListener("click", () => {
        const mbps = Number(btn.dataset.mbps);
        $("custom-bwlimit").value = mbps;
        applyThrottle(mbps, btn.dataset.profile);
      });
    });
    $("apply-throttle-btn").addEventListener("click", () => {
      applyThrottle(Number($("custom-bwlimit").value), "custom");
    });
  }

  function logoutLocal() {
    state.token = "";
    state.user = null;
    state.selectedItems.clear();
    state.browseData = null;
    state.tasks = [];
    state.syncs = [];
    sessionStorage.removeItem("mx_token");
    if (state.ws) {
      state.ws.close();
      state.ws = null;
    }
    $("app-view").classList.add("hidden");
    $("login-view").classList.remove("hidden");
  }

  async function enterWorkspace() {
    $("login-view").classList.add("hidden");
    $("app-view").classList.remove("hidden");

    $("beamline-badge").textContent = state.beamlineName;
    $("user-display-name").textContent = state.user.display_name || state.user.username;
    $("reconnect-mock-btn").classList.toggle("hidden", state.appMode !== "mock");
    $("open-admin-btn").classList.toggle("hidden", state.user.role !== "admin");

    connectWebSocket();
    await Promise.all([loadDisks(), loadDirectory(null), loadTasks(), loadSyncs()]);
  }

  // ==================== 实时进度 WebSocket ====================
  function connectWebSocket() {
    if (state.ws) state.ws.close();
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws/tasks?token=${encodeURIComponent(state.token)}`);
    ws.onmessage = (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        if (msg.type === "task_update" && msg.task) {
          upsertTask(msg.task);
        } else if (msg.type === "sync_update" && msg.sync) {
          upsertSync(msg.sync);
        }
      } catch (_) {}
    };
    ws.onclose = async (evt) => {
      if (!state.token) return;
      // 若服务端返回未授权或重启导致 token 失效，先核验登录态，失效则直接退回登录页不再循环重连
      if (evt.code === 4401) {
        logoutLocal();
        showToast("登录已过期，请重新登录");
        return;
      }
      try {
        await api("/api/auth/me");
        setTimeout(() => {
          if (state.token) connectWebSocket();
        }, 3000);
      } catch (_) {
        // api() 收到 401 时会自动调用 logoutLocal()
      }
    };
    state.ws = ws;
  }

  function upsertTask(task) {
    const idx = state.tasks.findIndex((t) => t.task_id === task.task_id);
    if (idx >= 0) {
      const prev = state.tasks[idx].status;
      state.tasks[idx] = task;
      if (prev !== "completed" && task.status === "completed") {
        showToast("拷贝完成！您可以点击“安全弹出 U 盘”拔出硬盘。", "success");
        loadDisks();
      } else if (prev !== "failed" && task.status === "failed") {
        showToast(`拷贝失败：${task.error_message || ""}`, "error");
      }
    } else {
      state.tasks.unshift(task);
    }
    renderTasks();
  }

  // ==================== 步骤 1：U 盘列表 ====================
  async function loadDisks() {
    try {
      state.disks = await api("/api/usb/disks");
      const currentValid = state.disks.find((d) => d.disk_id === state.selectedDiskId && !d.busy_by_other);
      if (state.disks.length > 0 && !currentValid) {
        const preferred = state.disks.find(
          (d) => !d.busy_by_other && d.is_writable && !["vfat", "fat32"].includes(d.filesystem.toLowerCase())
        );
        const fallback = state.disks.find((d) => !d.busy_by_other);
        state.selectedDiskId = preferred ? preferred.disk_id : fallback ? fallback.disk_id : "";
      } else if (state.disks.length === 0) {
        state.selectedDiskId = "";
      }
      renderDisks();
      updateUsbTargetBar();
      updateActionBar();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  function updateUsbTargetBar() {
    const bar = $("usb-target-bar");
    const disk = state.disks.find((d) => d.disk_id === state.selectedDiskId && !d.busy_by_other);
    if (!disk) {
      bar.classList.add("hidden");
      return;
    }
    bar.classList.remove("hidden");
    const sub = state.diskTargetSubdirs.get(disk.disk_id) || "";
    if (!sub) {
      $("usb-target-display").textContent = `${disk.label} / (自动按课题与日期建文件夹)`;
    } else if (sub === ".") {
      $("usb-target-display").textContent = `${disk.label} / (硬盘根目录)`;
    } else {
      $("usb-target-display").textContent = `${disk.label} / ${sub}`;
    }
  }

  async function openUsbFolderPicker() {
    const disk = state.disks.find((d) => d.disk_id === state.selectedDiskId && !d.busy_by_other);
    if (!disk) {
      showToast("请先选择一块可用的移动硬盘", "error");
      return;
    }
    $("usb-picker-title").textContent = `选择目标文件夹 · ${disk.label}`;
    $("usb-new-folder-input").value = "";
    $("usb-folder-modal").classList.remove("hidden");
    const saved = state.diskTargetSubdirs.get(disk.disk_id) || "";
    await loadUsbFolders(disk.disk_id, saved === "." ? "" : saved);
  }

  function closeUsbFolderPicker() {
    $("usb-folder-modal").classList.add("hidden");
  }

  async function loadUsbFolders(diskId, subpath = "") {
    const listEl = $("usb-folder-list");
    listEl.innerHTML = `<div class="empty-tip">正在读取目录...</div>`;
    try {
      const qs = subpath ? `?subpath=${encodeURIComponent(subpath)}` : "";
      const data = await api(`/api/usb/disks/${encodeURIComponent(diskId)}/browse${qs}`);
      state.usbPickerData = data;
      $("usb-cur-path").textContent = data.current_subpath ? `${data.disk_label} / ${data.current_subpath}` : `${data.disk_label} /`;
      $("usb-up-btn").disabled = data.parent_subpath === null;
      $("usb-mkdir-btn").disabled = !data.is_writable;
      $("usb-new-folder-input").disabled = !data.is_writable;

      if (!data.folders.length) {
        listEl.innerHTML = `<div class="empty-tip">当前目录下没有子文件夹，可直接点“就拷到这里”或在上方新建文件夹。</div>`;
        return;
      }

      const folderSvg = `<svg width="18" height="18" viewBox="0 0 20 20" fill="#f59e0b"><path d="M2.5 5.5A1.5 1.5 0 0 1 4 4h3.4l1.5 1.8H16A1.5 1.5 0 0 1 17.5 7.3v7.2A1.5 1.5 0 0 1 16 16H4a1.5 1.5 0 0 1-1.5-1.5v-9z"/></svg>`;
      listEl.innerHTML = data.folders
        .map(
          (f) => `
            <div class="usb-folder-row" data-subpath="${escapeHtml(f.subpath)}">
              <span class="usb-folder-name">${folderSvg}<span>${escapeHtml(f.name)}</span></span>
              <span class="usb-folder-time">${escapeHtml(f.modified_at || "")} · 点击进入</span>
            </div>
          `
        )
        .join("");

      listEl.querySelectorAll(".usb-folder-row").forEach((row) => {
        row.addEventListener("click", () => loadUsbFolders(diskId, row.dataset.subpath));
      });
    } catch (err) {
      listEl.innerHTML = `<div class="empty-tip">${escapeHtml(err.message)}</div>`;
    }
  }

  async function createUsbFolder() {
    if (!state.usbPickerData) return;
    const input = $("usb-new-folder-input");
    const name = input.value.trim();
    if (!name) {
      showToast("请输入要新建的文件夹名称", "error");
      input.focus();
      return;
    }
    const btn = $("usb-mkdir-btn");
    btn.disabled = true;
    try {
      const res = await api(`/api/usb/disks/${encodeURIComponent(state.usbPickerData.disk_id)}/mkdir`, {
        method: "POST",
        body: JSON.stringify({
          parent_subpath: state.usbPickerData.current_subpath || "",
          folder_name: name,
        }),
      });
      input.value = "";
      showToast(`已创建并进入文件夹「${res.name}」`, "success");
      await loadUsbFolders(state.usbPickerData.disk_id, res.subpath);
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  }

  function renderDisks() {
    const el = $("disk-strip");
    if (!state.disks.length) {
      el.innerHTML = `<div class="empty-tip">未检测到 U 盘或移动硬盘，请插入后点击右上角“刷新 U 盘”。</div>`;
      return;
    }

    el.innerHTML = state.disks
      .map((d) => {
        const locked = Boolean(d.busy_by_other);
        const selected = !locked && d.disk_id === state.selectedDiskId;
        const isWarnFs = ["vfat", "fat32", "msdos"].includes(d.filesystem.toLowerCase()) || !d.is_writable;
        const busyBadge = locked
          ? `<span class="disk-fs busy">占用中</span>`
          : d.busy
          ? `<span class="disk-fs active-copy">拷贝中</span>`
          : `<span class="disk-fs ${isWarnFs ? "warn" : ""}">${escapeHtml(d.filesystem)}</span>`;
        const busyLine = d.busy_message
          ? `<div class="${locked ? "disk-busy-line" : "disk-warn-line"}">${escapeHtml(d.busy_message)}</div>`
          : "";
        const warnLine = !locked && d.warnings.length
          ? `<div class="disk-warn-line">${escapeHtml(d.warnings[0])}</div>`
          : "";
        return `
          <div class="disk-item ${selected ? "selected" : ""} ${locked ? "locked" : ""}" data-disk-id="${escapeHtml(d.disk_id)}" data-locked="${locked ? "1" : "0"}" title="${locked ? "正被其他拷贝任务占用" : "单击选中，双击进入硬盘选择或新建文件夹"}">
            <div class="disk-row">
              <span class="disk-name">${escapeHtml(d.label)}</span>
              ${busyBadge}
            </div>
            <div class="disk-row">
              <span class="disk-space">可用 <strong>${fmtBytes(d.free_bytes)}</strong> / ${fmtBytes(d.total_bytes)}</span>
              <button class="btn btn-subtle btn-sm eject-btn" data-eject-id="${escapeHtml(d.disk_id)}" ${d.busy ? "disabled" : ""}>安全弹出</button>
            </div>
            ${busyLine}
            ${warnLine}
          </div>
        `;
      })
      .join("");

    function selectDiskInDom(diskId) {
      state.selectedDiskId = diskId;
      el.querySelectorAll(".disk-item").forEach((item) => {
        const isLocked = item.dataset.locked === "1";
        item.classList.toggle("selected", !isLocked && item.dataset.diskId === diskId);
      });
      updateUsbTargetBar();
      updateActionBar();
    }

    el.querySelectorAll(".disk-item").forEach((card) => {
      card.addEventListener("click", (e) => {
        if (e.target.closest(".eject-btn")) return;
        if (card.dataset.locked === "1") {
          showToast("该硬盘正被其他拷贝任务占用，请选择您自己的移动硬盘。", "error");
          return;
        }
        selectDiskInDom(card.dataset.diskId);
      });

      card.addEventListener("dblclick", (e) => {
        if (e.target.closest(".eject-btn")) return;
        if (card.dataset.locked === "1") {
          showToast("该硬盘正被其他拷贝任务占用，无法进入。", "error");
          return;
        }
        selectDiskInDom(card.dataset.diskId);
        openUsbFolderPicker();
      });
    });

    el.querySelectorAll(".eject-btn").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        handleEject(btn.dataset.ejectId, btn);
      });
    });
  }

  async function handleEject(diskId, btnEl) {
    if (btnEl) {
      btnEl.disabled = true;
      btnEl.textContent = "正在弹出...";
    }
    try {
      const res = await api(`/api/usb/disks/${encodeURIComponent(diskId)}/eject`, { method: "POST" });
      showToast(res.message, "success");
      await loadDisks();
    } catch (err) {
      showToast(err.message, "error");
      if (btnEl) {
        btnEl.disabled = false;
        btnEl.textContent = "安全弹出";
      }
    }
  }

  // ==================== 步骤 2：我的数据文件夹 ====================
  async function loadDirectory(path, limit = 300) {
    const wrap = $("file-list-wrap");
    if (wrap) {
      wrap.style.opacity = "0.55";
    }
    try {
      const params = new URLSearchParams();
      if (path) params.set("path", path);
      if (limit !== 300) params.set("limit", String(limit));
      const qs = params.toString() ? `?${params.toString()}` : "";
      state.browseData = await api(`/api/data/browse${qs}`);
      renderDirectory();
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      if (wrap) wrap.style.opacity = "1";
    }
  }

  function renderDirectory() {
    const d = state.browseData;
    const wrap = $("file-list-wrap");
    if (!d || !d.current_path) {
      $("current-browse-path").textContent = "当前账号下暂无可用实验数据目录";
      $("browse-up-btn").disabled = true;
      wrap.innerHTML = `<div class="empty-tip">暂未检测到您的实验数据目录，请确认是否已开始采集。</div>`;
      return;
    }

    $("current-browse-path").textContent = d.current_path;
    $("browse-up-btn").disabled = !d.parent_path;

    // 多个根目录时才显示切换下拉框
    const rootSel = $("allowed-root-select");
    if (d.allowed_roots.length > 1) {
      rootSel.classList.remove("hidden");
      rootSel.innerHTML = d.allowed_roots
        .map((r) => `<option value="${escapeHtml(r)}" ${d.current_path.startsWith(r) ? "selected" : ""}>${escapeHtml(r)}</option>`)
        .join("");
    } else {
      rootSel.classList.add("hidden");
    }

    if (!d.entries.length) {
      wrap.innerHTML = `<div class="empty-tip">当前文件夹为空</div>`;
      return;
    }

    const allChecked = d.entries.every((e) => state.selectedItems.has(e.path));

    const rows = d.entries
      .map((e) => {
        const checked = state.selectedItems.has(e.path);
        const icon = e.is_dir
          ? `<svg width="18" height="18" viewBox="0 0 20 20" fill="#f59e0b"><path d="M2.5 5.5A1.5 1.5 0 0 1 4 4h3.4l1.5 1.8H16A1.5 1.5 0 0 1 17.5 7.3v7.2A1.5 1.5 0 0 1 16 16H4a1.5 1.5 0 0 1-1.5-1.5v-9z"/></svg>`
          : `<svg width="17" height="17" viewBox="0 0 20 20" fill="none" stroke="#64748b" stroke-width="1.6"><path d="M5 3.5h6.5L15.5 7.5v9H5v-13z"/><path d="M11.5 3.5v4h4"/></svg>`;

        const nameCell = e.is_dir
          ? `<a class="folder-link" data-open-dir="${escapeHtml(e.path)}">${icon}<span>${escapeHtml(e.name)}</span></a>`
          : `<span class="file-name-plain">${icon}<span>${escapeHtml(e.name)}</span></span>`;

        const countText = !e.is_dir
          ? "文件"
          : e.file_count < 0
          ? "文件夹"
          : `${e.file_count} 个文件`;
        const sizeText = e.size_bytes < 0 ? "—" : fmtBytes(e.size_bytes);

        return `
          <tr>
            <td style="width:44px">
              <input type="checkbox" class="row-cb"
                     data-path="${escapeHtml(e.path)}"
                     data-name="${escapeHtml(e.name)}"
                     data-size="${e.size_bytes}"
                     ${checked ? "checked" : ""} />
            </td>
            <td>${nameCell}</td>
            <td class="muted-col">${countText}</td>
            <td class="size-col">${sizeText}</td>
            <td class="muted-col">${escapeHtml(e.modified_at || "")}</td>
          </tr>
        `;
      })
      .join("");

    const truncBanner = d.truncated
      ? `<div style="padding:10px 14px;background:#f8fafc;border-top:1px solid #e2e8f0;font-size:12px;color:#475569;display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">
           <span>当前目录共有 <strong>${d.total_entries}</strong> 项，为保证流畅仅预览前 ${d.entries.length} 项（如需拷整个目录，直接返回上一级勾选该文件夹即可一键全拷）。</span>
           <button type="button" class="btn btn-subtle btn-sm" id="load-all-entries-btn">展开全部 ${d.total_entries} 项</button>
         </div>`
      : "";

    wrap.innerHTML = `
      <table class="file-table">
        <thead>
          <tr>
            <th style="width:44px"><input type="checkbox" id="check-all-cb" ${allChecked ? "checked" : ""} /></th>
            <th>文件夹 / 文件名（点击文件夹可进入查看）</th>
            <th>类型</th>
            <th>大小</th>
            <th>更新时间</th>
          </tr>
        </thead>
        <tbody>${rows}</tbody>
      </table>
      ${truncBanner}
    `;

    const loadAllBtn = $("load-all-entries-btn");
    if (loadAllBtn) {
      loadAllBtn.addEventListener("click", () => loadDirectory(d.current_path, Math.min(50000, d.total_entries + 100)));
    }

    $("check-all-cb").addEventListener("change", (e) => {
      const checked = e.target.checked;
      for (const entry of d.entries) {
        if (checked) {
          state.selectedItems.set(entry.path, {
            path: entry.path,
            name: entry.name,
            size_bytes: entry.size_bytes,
          });
        } else {
          state.selectedItems.delete(entry.path);
        }
      }
      renderDirectory();
      updateActionBar();
    });

    wrap.querySelectorAll(".row-cb").forEach((cb) => {
      cb.addEventListener("change", () => {
        if (cb.checked) {
          state.selectedItems.set(cb.dataset.path, {
            path: cb.dataset.path,
            name: cb.dataset.name,
            size_bytes: Number(cb.dataset.size),
          });
        } else {
          state.selectedItems.delete(cb.dataset.path);
        }
        const allNow = d.entries.every((entry) => state.selectedItems.has(entry.path));
        $("check-all-cb").checked = allNow;
        updateActionBar();
      });
    });

    wrap.querySelectorAll(".folder-link").forEach((a) => {
      a.addEventListener("click", () => loadDirectory(a.dataset.openDir));
    });
  }

  function updateActionBar() {
    let total = 0;
    let hasUnknownDir = false;
    for (const item of state.selectedItems.values()) {
      if ((item.size_bytes ?? -1) < 0) {
        hasUnknownDir = true;
      } else {
        total += item.size_bytes || 0;
      }
    }
    const count = state.selectedItems.size;
    $("selected-count").textContent = String(count);
    $("selected-size").textContent =
      count === 0 ? "0 B" : hasUnknownDir ? (total > 0 ? `${fmtBytes(total)} + 文件夹（拷贝时自动计算）` : "拷贝时自动计算") : fmtBytes(total);
    $("clear-sel-btn").classList.toggle("hidden", count === 0);
    $("direct-download-btn").disabled = count === 0;
    $("start-autosync-btn").disabled = count === 0 || !state.selectedDiskId;
    $("start-copy-btn").disabled = count === 0 || !state.selectedDiskId;
  }

  async function startAutoSyncFlow() {
    const sourcePaths = Array.from(state.selectedItems.keys());
    if (!state.selectedDiskId || !sourcePaths.length) return;

    const btn = $("start-autosync-btn");
    btn.disabled = true;
    btn.textContent = "正在开启自动同步...";

    try {
      const check = await api("/api/usb/preflight", {
        method: "POST",
        body: JSON.stringify({
          disk_id: state.selectedDiskId,
          source_paths: sourcePaths,
        }),
      });
      if (!check.passed) {
        $("error-modal-body").innerHTML = `
          <div class="alert alert-error">
            ${check.errors.map((e) => `<div>• ${escapeHtml(e)}</div>`).join("")}
          </div>
          <p style="margin:0;color:#475569;font-size:13px">请处理上述异常后再开启边采边拷。</p>
        `;
        $("error-modal").classList.remove("hidden");
        return;
      }

      const proposal = (state.user.proposals && state.user.proposals[0]) || state.user.username;
      const targetSubdir = state.diskTargetSubdirs.get(state.selectedDiskId) || "";
      const sync = await api("/api/sync/start", {
        method: "POST",
        body: JSON.stringify({
          disk_id: state.selectedDiskId,
          proposal_code: proposal,
          target_subdir: targetSubdir,
          source_paths: sourcePaths,
          interval_seconds: 30,
        }),
      });

      upsertSync(sync);
      loadDisks();
      showToast("已开启边采边拷：每 30 秒自动增量同步新增数据！", "success");
      $("progress-card").scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      btn.textContent = "边采边拷（自动同步）";
      updateActionBar();
    }
  }

  async function startDirectDownload() {
    const sourcePaths = Array.from(state.selectedItems.keys());
    if (!sourcePaths.length) return;

    const btn = $("direct-download-btn");
    btn.disabled = true;
    btn.textContent = "正在准备下载流...";
    try {
      const res = await api("/api/data/download-ticket", {
        method: "POST",
        body: JSON.stringify({ source_paths: sourcePaths }),
      });
      showToast(`开始流式下载 ${res.filename}（共 ${res.total_files} 个文件 · ${fmtBytes(res.total_bytes)}）`, "success");
      // 触发浏览器原生下载流，直接写入客户端本地磁盘，不占内存
      const link = document.createElement("a");
      link.href = res.download_url;
      link.download = res.filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      btn.textContent = "直接下载到本机 (.tar)";
      updateActionBar();
    }
  }

  // ==================== 一键开始拷贝（后台自动体检） ====================
  async function startCopyFlow() {
    const sourcePaths = Array.from(state.selectedItems.keys());
    if (!state.selectedDiskId || !sourcePaths.length) return;

    const btn = $("start-copy-btn");
    btn.disabled = true;
    btn.textContent = "正在检查 U 盘并启动...";

    try {
      // 1. 后台静默体检（空间、可写性、FAT32 限制），有问题才弹窗拦截
      const check = await api("/api/usb/preflight", {
        method: "POST",
        body: JSON.stringify({
          disk_id: state.selectedDiskId,
          source_paths: sourcePaths,
        }),
      });

      if (!check.passed) {
        $("error-modal-body").innerHTML = `
          <div class="alert alert-error">
            ${check.errors.map((e) => `<div>• ${escapeHtml(e)}</div>`).join("")}
          </div>
          <p style="margin:0;color:#475569;font-size:13px">请清理 U 盘空间或更换 exFAT / NTFS 移动硬盘后重试。</p>
        `;
        $("error-modal").classList.remove("hidden");
        return;
      }

      // 2. 自动发起拷贝（默认开启增量同步 + 快速完整性校验，尊重用户选定的移动硬盘目标目录）
      const proposal = (state.user.proposals && state.user.proposals[0]) || state.user.username;
      const targetSubdir = state.diskTargetSubdirs.get(state.selectedDiskId) || "";
      const task = await api("/api/tasks", {
        method: "POST",
        body: JSON.stringify({
          disk_id: state.selectedDiskId,
          proposal_code: proposal,
          target_subdir: targetSubdir,
          source_paths: sourcePaths,
          verify_mode: "quick",
          incremental: true,
        }),
      });

      upsertTask(task);
      loadDisks();
      showToast("已开始增量拷贝，正在写入 U 盘...", "success");
      $("progress-card").scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      btn.textContent = "增量拷贝到 U 盘";
      updateActionBar();
    }
  }

  // ==================== 步骤 3：拷贝与自动同步进度 ====================
  async function loadTasks() {
    try {
      state.tasks = await api("/api/tasks?scope=mine");
      renderTasks();
    } catch (_) {}
  }

  async function loadSyncs() {
    try {
      state.syncs = await api("/api/sync?scope=mine");
      renderTasks();
    } catch (_) {}
  }

  function upsertSync(sync) {
    const idx = state.syncs.findIndex((s) => s.sync_id === sync.sync_id);
    if (idx >= 0) {
      const prev = state.syncs[idx].status;
      state.syncs[idx] = sync;
      if (prev !== "completed" && sync.status === "completed") {
        showToast("自动同步已停止并完成最终补齐校验，可以安全弹出 U 盘！", "success");
        loadDisks();
      } else if (prev !== "failed" && sync.status === "failed") {
        showToast(`自动同步异常：${sync.error_message || ""}`, "error");
        loadDisks();
      }
    } else {
      state.syncs.unshift(sync);
    }
    renderTasks();
  }

  function renderErrorDiagHtml(item, retryBtnHtml = "") {
    if (!item.error_message && (!item.error_items || !item.error_items.length)) return "";
    const locParts = [];
    if (item.failed_folder) locParts.push(`出错文件夹：${item.failed_folder}`);
    if (item.failed_file) locParts.push(`出错文件：${item.failed_file}`);
    const locHtml = locParts.length
      ? `<div class="err-diag-loc">${escapeHtml(locParts.join("  |  "))}</div>`
      : "";

    const extraItems = (item.error_items || []).slice(0, 6);
    const listHtml =
      extraItems.length > 1
        ? `<ul class="err-diag-list">${extraItems
            .map(
              (e) =>
                `<li><code>${escapeHtml(e.folder)}${e.file ? "/" + escapeHtml(e.file) : ""}</code> — ${escapeHtml(e.reason)}</li>`
            )
            .join("")}</ul>`
        : "";

    return `
      <div class="task-err-bar">
        <div class="err-diag-head">
          <span>${escapeHtml(item.error_message || "拷贝过程中出现报错")}</span>
          ${retryBtnHtml}
        </div>
        ${locHtml}
        ${listHtml}
      </div>
    `;
  }

  function renderTasks() {
    const card = $("progress-card");
    const syncEl = $("sync-list");
    const container = $("task-list");
    const recentSyncs = state.syncs.slice(0, 3);
    const recent = state.tasks.slice(0, 5);

    if (!recentSyncs.length && !recent.length) {
      card.classList.add("hidden");
      return;
    }

    card.classList.remove("hidden");

    // 渲染自动同步卡片
    const syncStatusMap = {
      watching: "边采边拷监听中",
      syncing: "正在同步新增文件",
      finalizing: "正在最终校验收尾",
      completed: "同步已完成，可安全弹出",
      failed: "同步异常",
    };

    syncEl.innerHTML = recentSyncs
      .map((s) => {
        const isLive = ["watching", "syncing"].includes(s.status);
        const isFinalizing = s.status === "finalizing";
        const upToDate = s.status === "watching" && s.is_up_to_date;
        const pillClass = upToDate ? "status-uptodate" : `status-${s.status}`;
        const pillLabel = upToDate ? "当前已全部同步 · 等待新数据" : (syncStatusMap[s.status] || s.status);

        const btns = isLive
          ? `<div class="head-actions">
               <button class="btn btn-subtle btn-sm trigger-sync-btn" data-sync-id="${escapeHtml(s.sync_id)}">立即同步一次</button>
               <button class="btn btn-danger btn-sm stop-sync-btn" data-sync-id="${escapeHtml(s.sync_id)}">结束同步并校验</button>
             </div>`
          : isFinalizing
          ? `<span style="font-size:12px;color:#1d4ed8">正在补齐最后新增文件并校验...</span>`
          : "";

        const liveUpToDateHint = upToDate
          ? `<div class="sync-hint-line">
               当前已与源目录完全一致（${s.synced_files}/${s.source_total_files || s.synced_files} 个文件 · ${fmtBytes(s.synced_bytes)}）。如采数已全部结束，请点右上角「结束同步并校验」即可安全拔盘。
             </div>`
          : "";

        const doneBar =
          s.status === "completed"
            ? `<div class="task-done-bar">
                 <span>共完成 ${s.sync_rounds} 轮自动同步，已同步 ${s.synced_files} 个文件（${fmtBytes(s.synced_bytes)}）且校验通过</span>
                 <button class="btn btn-success btn-sm done-eject-btn" data-disk-id="${escapeHtml(s.disk_id)}">安全弹出 U 盘</button>
               </div>`
            : "";

        const skipTip = s.skipped_writing_files > 0 ? ` · 暂跳过 ${s.skipped_writing_files} 个正在写入的文件（下轮补齐）` : "";
        const errBar = renderErrorDiagHtml(s);

        return `
          <div class="task-item ${isLive || isFinalizing ? "sync-item" : ""}">
            <div class="task-head">
              <div class="task-title">
                <span class="status-pill ${pillClass}">${pillLabel}</span>
                <span>目标 U 盘：${escapeHtml(s.disk_label)}</span>
              </div>
              ${btns}
            </div>
            <div class="task-meta">
              <span>已同步 <strong>${s.sync_rounds}</strong> 轮 · 进度 ${s.synced_files}/${s.source_total_files || s.synced_files} 个文件（${fmtBytes(s.synced_bytes)}）${skipTip}</span>
              <span>${isLive ? `每 ${s.interval_seconds} 秒自动检测 · 最近同步 ${s.last_sync_at || "进行中"}` : escapeHtml(s.finished_at || s.created_at)}</span>
            </div>
            ${liveUpToDateHint}
            ${doneBar}
            ${errBar}
          </div>
        `;
      })
      .join("");

    syncEl.querySelectorAll(".trigger-sync-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await api(`/api/sync/${encodeURIComponent(btn.dataset.syncId)}/trigger`, { method: "POST" });
          showToast("已触发立即增量同步");
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });

    syncEl.querySelectorAll(".stop-sync-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        btn.textContent = "正在收尾...";
        try {
          await api(`/api/sync/${encodeURIComponent(btn.dataset.syncId)}/stop`, { method: "POST" });
          showToast("正在做最后一次补齐与校验，请稍候...");
        } catch (err) {
          showToast(err.message, "error");
          btn.disabled = false;
          btn.textContent = "结束同步并校验";
        }
      });
    });

    syncEl.querySelectorAll(".done-eject-btn").forEach((btn) => {
      btn.addEventListener("click", () => handleEject(btn.dataset.diskId, btn));
    });

    // 渲染单次增量拷贝卡片
    const statusMap = {
      queued: "排队中",
      running: "正在拷贝",
      verifying: "校验中",
      completed: "已完成",
      failed: "拷贝失败",
      cancelled: "已取消",
    };

    container.innerHTML = recent
      .map((t) => {
        const active = ["queued", "running", "verifying"].includes(t.status);
        const pct = Math.min(100, Math.max(0, t.progress_percent || 0));
        const cancelBtn = active
          ? `<button class="btn btn-danger btn-sm cancel-task-btn" data-task-id="${escapeHtml(t.task_id)}">取消</button>`
          : "";

        const doneBar =
          t.status === "completed"
            ? `<div class="task-done-bar">
                 <span>拷贝完成并校验通过（共 ${t.copied_files} 个文件 · ${fmtBytes(t.copied_bytes)}）</span>
                 <div class="head-actions">
                   <button class="btn btn-subtle btn-sm resync-task-btn" data-task-id="${escapeHtml(t.task_id)}">再次增量补齐</button>
                   <button class="btn btn-success btn-sm done-eject-btn" data-disk-id="${escapeHtml(t.disk_id)}">安全弹出 U 盘</button>
                 </div>
               </div>`
            : "";

        const retryBtn =
          t.status === "failed"
            ? `<button class="btn btn-primary btn-sm resync-task-btn" data-task-id="${escapeHtml(t.task_id)}">继续增量续拷</button>`
            : "";
        const errBar = renderErrorDiagHtml(t, retryBtn);

        return `
          <div class="task-item">
            <div class="task-head">
              <div class="task-title">
                <span class="status-pill status-${t.status}">${statusMap[t.status] || t.status}</span>
                <span>目标 U 盘：${escapeHtml(t.disk_label)}</span>
              </div>
              ${cancelBtn}
            </div>
            <div class="progress-track">
              <div class="progress-fill ${t.status === "completed" ? "done" : ""}" style="width:${pct}%"></div>
            </div>
            <div class="task-meta">
              <span>进度 ${pct.toFixed(1)}%（${t.copied_files}/${t.total_files} 个文件 · ${fmtBytes(t.copied_bytes)} / ${fmtBytes(t.total_bytes)}）</span>
              <span>${active ? `速度 ${t.speed_mbps.toFixed(1)} MB/s · 剩余 ${fmtEta(t.eta_seconds)}` : escapeHtml(t.finished_at || t.created_at)}</span>
            </div>
            ${doneBar}
            ${errBar}
          </div>
        `;
      })
      .join("");

    container.querySelectorAll(".cancel-task-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const updated = await api(`/api/tasks/${encodeURIComponent(btn.dataset.taskId)}/cancel`, { method: "POST" });
          upsertTask(updated);
          showToast("已取消拷贝任务");
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });

    container.querySelectorAll(".resync-task-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const old = state.tasks.find((t) => t.task_id === btn.dataset.taskId);
        if (!old) return;
        const targetSubdir = state.diskTargetSubdirs.get(old.disk_id) || "";
        try {
          const task = await api("/api/tasks", {
            method: "POST",
            body: JSON.stringify({
              disk_id: old.disk_id,
              proposal_code: old.proposal_code,
              target_subdir: targetSubdir,
              source_paths: old.source_paths,
              verify_mode: "quick",
              incremental: true,
              note: `增量补齐自 ${old.task_id}`,
            }),
          });
          upsertTask(task);
          loadDisks();
          showToast("已启动增量补齐（自动跳过已拷文件）", "success");
        } catch (err) {
          showToast(err.message, "error");
        }
      });
    });

    container.querySelectorAll(".done-eject-btn").forEach((btn) => {
      btn.addEventListener("click", () => handleEject(btn.dataset.diskId, btn));
    });
  }

  // ==================== 管理员弹窗 ====================
  async function loadAdminPanel() {
    try {
      const [throttle, logs] = await Promise.all([
        api("/api/admin/throttle"),
        api("/api/admin/audit?limit=25"),
      ]);
      $("custom-bwlimit").value = throttle.bwlimit_mbps;
      const list = $("audit-list");
      list.innerHTML = logs.length
        ? logs
            .map(
              (l) => `
                <div class="audit-row">
                  <span><strong>${escapeHtml(l.username)}</strong> · ${escapeHtml(l.action)}</span>
                  <span style="color:#64748b">${escapeHtml(l.created_at)}</span>
                </div>
              `
            )
            .join("")
        : `<div class="empty-tip">暂无日志</div>`;
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function applyThrottle(mbps, profileName) {
    try {
      const res = await api("/api/admin/throttle", {
        method: "PUT",
        body: JSON.stringify({ bwlimit_mbps: mbps, profile_name: profileName }),
      });
      showToast(`全局拷贝限速已设为 ${res.bwlimit_mbps} MB/s`, "success");
      loadAdminPanel();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  init();
})();
