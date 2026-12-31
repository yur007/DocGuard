(() => {
  "use strict";

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  const sysState = {
    activeView: "cache",
    initialized: false,
    caches: [],
    selectedCacheIds: new Set(),
    procs: [],
    startupItems: [],
    ctxItems: [],
    ctxLoadedOnce: false,
    netStatus: null,
    regItems: [],
    selectedRegIds: new Set(),
    regLoadedOnce: false,
  };

  function esc(str) {
    return String(str == null ? "" : str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function formatSize(bytes) {
    let n = Number(bytes || 0);
    if (n < 1024) return `${n} B`;
    const units = ["KB", "MB", "GB", "TB"];
    for (const u of units) {
      n /= 1024;
      if (n < 1024) return `${n.toFixed(2)} ${u}`;
    }
    return `${n.toFixed(2)} PB`;
  }

  let toastTimer = null;
  function showToast(msg, type = "") {
    const el = $("#toast");
    if (!el) return;
    el.textContent = msg;
    el.className = "toast" + (type ? ` ${type}` : "");
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      el.hidden = true;
    }, 4500);
  }

  async function api(url, method = "GET", body = null) {
    const opts = { method, headers: {} };
    if (body !== null) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(url, opts);
    const data = await res.json();
    if (!res.ok || data.ok === false) {
      throw new Error(data.error || `请求失败 (${res.status})`);
    }
    return data;
  }

  // ---------------- Overview cards ----------------
  function renderOverview(ov) {
    if (!ov) return;
    const ram = ov.ram || {};
    $("#sysStatRam").textContent = `${ram.used_pct ?? "-"}%`;
    $("#sysStatRamSub").textContent = `已用 ${ram.used_gb ?? "-"} GB · 可用 ${ram.free_gb ?? "-"} GB / 总计 ${ram.total_gb ?? "-"} GB`;

    const c = ov.c_drive;
    if (c) {
      $("#sysStatCDrive").textContent = `${c.free_gb} GB`;
      $("#sysStatCDriveSub").textContent = `剩余 ${c.free_pct}%（共 ${c.total_gb} GB）${c.low_space ? " · 空间偏紧" : ""}`;
    }
  }

  async function refreshOverview() {
    try {
      const res = await api("/api/sys/overview");
      renderOverview(res.overview);
    } catch (err) {
      showToast(`读取系统状态失败：${err.message}`, "error");
    }
  }

  // ---------------- Subview switching ----------------
  function switchSysView(view) {
    sysState.activeView = view;
    $$(".sys-sub-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.sysview === view);
    });
    ["cache", "proc", "startup", "ctx", "net", "reg", "empty"].forEach((v) => {
      const el = $(`#sysview-${v}`);
      if (el) el.hidden = v !== view;
    });

    if (view === "proc" && sysState.procs.length === 0) {
      loadProcesses();
    } else if (view === "startup" && sysState.startupItems.length === 0) {
      loadStartupItems();
    } else if (view === "ctx" && !sysState.ctxLoadedOnce) {
      loadContextMenuItems();
    } else if (view === "net" && !sysState.netStatus) {
      loadNetworkStatus();
    } else if (view === "reg" && !sysState.regLoadedOnce) {
      scanOrphanRegistry();
    }
  }

  window.onSysCleanTabActivated = function () {
    refreshOverview();
    if (!sysState.initialized) {
      sysState.initialized = true;
      scanCaches();
      loadNetworkStatus();
    }
  };

  // ---------------- 1. Cache & Junk Cleaner ----------------
  function updateCleanCacheButton() {
    let totalBytes = 0;
    let cnt = 0;
    for (const c of sysState.caches) {
      if (sysState.selectedCacheIds.has(c.id)) {
        totalBytes += Number(c.size_bytes || 0);
        cnt += 1;
      }
    }
    const btn = $("#btnSysCleanCaches");
    btn.disabled = cnt === 0;
    btn.textContent = `彻底清理已选缓存 (${formatSize(totalBytes)})`;
  }

  function renderCaches() {
    const tbody = $("#sysCachesTableBody");
    if (!sysState.caches.length) {
      tbody.innerHTML = `<tr><td colspan="5" class="empty-cell">暂无可扫描的缓存分类。</td></tr>`;
      updateCleanCacheButton();
      return;
    }

    tbody.innerHTML = sysState.caches
      .map((c) => {
        const checked = sysState.selectedCacheIds.has(c.id) ? "checked" : "";
        const adminBadge = c.requires_admin
          ? ` <span class="sys-badge sys-badge-warn">需 UAC 管理员</span>`
          : "";
        const sampleHtml = (c.sample_paths || []).length
          ? `<div class="sys-path-sample">${esc(c.sample_paths.slice(0, 2).join("  |  "))}${c.paths_count > 2 ? ` 等 ${c.paths_count} 处` : ""}</div>`
          : "";
        const sizeCls = c.size_bytes >= 200 * 1024 * 1024 ? "sys-high-ram" : "";
        return `
          <tr>
            <td class="col-check"><input type="checkbox" class="sys-cache-cb" data-cache-id="${esc(c.id)}" ${checked}></td>
            <td><strong>${esc(c.name)}</strong>${adminBadge}</td>
            <td>
              <div>${esc(c.desc)}</div>
              ${sampleHtml}
            </td>
            <td style="text-align:right;font-variant-numeric:tabular-nums;">${Number(c.file_count || 0).toLocaleString()}</td>
            <td class="col-size ${sizeCls}">${esc(c.size_human)}</td>
          </tr>
        `;
      })
      .join("");
    updateCleanCacheButton();
  }

  async function scanCaches() {
    const btn = $("#btnSysScanCaches");
    btn.disabled = true;
    btn.textContent = "正在扫描缓存...";
    $("#sysCacheResultBanner").hidden = true;
    try {
      const res = await api("/api/sys/caches/scan");
      if (res.overview) renderOverview(res.overview);
      const data = res.caches || {};
      sysState.caches = data.categories || [];
      sysState.selectedCacheIds = new Set();
      for (const c of sysState.caches) {
        if (c.default_checked) sysState.selectedCacheIds.add(c.id);
      }
      $("#sysStatCache").textContent = data.total_human || "0 B";
      $("#sysStatCacheSub").textContent = `常规缓存 ${Number(data.total_files || 0).toLocaleString()} 个文件（${data.scanned_at || ""}）`;
      $("#sysCacheSummaryText").textContent = `扫描完成：检测到常规可清理临时缓存 ${data.total_human || "0 B"}（已默认勾选安全项，不含回收站与需管理员项）。`;
      renderCaches();
    } catch (err) {
      showToast(`扫描缓存失败：${err.message}`, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "扫描临时缓存";
    }
  }

  async function cleanSelectedCaches() {
    const ids = Array.from(sysState.selectedCacheIds);
    if (!ids.length) return;
    const hasRecycle = ids.includes("recycle_bin");
    const hasAdmin = ids.includes("sys_windows_cache");
    const extra = [
      hasRecycle ? "包含「清空系统回收站」" : "",
      hasAdmin ? "包含「系统级缓存（将弹出 UAC 确认）」" : "",
    ]
      .filter(Boolean)
      .join("，");
    if (!window.confirm(`确认彻底删除已勾选的 ${ids.length} 类临时缓存吗？${extra ? `\n注意：${extra}。` : ""}\n（绝不会触碰任何办公文档、浏览器密码或聊天记录）`)) {
      return;
    }

    const btn = $("#btnSysCleanCaches");
    btn.disabled = true;
    btn.textContent = "正在清理...";
    try {
      const res = await api("/api/sys/caches/clean", "POST", { ids });
      if (res.overview) renderOverview(res.overview);
      const msg = `清理完成：共释放 ${res.freed_human}，删除 ${Number(res.deleted_files || 0).toLocaleString()} 个临时文件${res.skipped_locked ? `（跳过 ${res.skipped_locked} 个正在被软件占用的文件）` : ""}。`;
      $("#sysCacheResultText").textContent = msg;
      $("#sysCacheResultBanner").hidden = false;
      showToast(msg, "success");
      await scanCaches();
    } catch (err) {
      showToast(`清理失败：${err.message}`, "error");
      updateCleanCacheButton();
    }
  }

  // ---------------- 2. Process & Memory Slimming ----------------
  function renderProcesses() {
    const kw = ($("#filterSysProcKw").value || "").trim().toLowerCase();
    const tbody = $("#sysProcsTableBody");
    const list = sysState.procs.filter((p) => {
      if (!kw) return true;
      return `${p.name} ${p.label} ${p.exe}`.toLowerCase().includes(kw);
    });
    if (!list.length) {
      tbody.innerHTML = `<tr><td colspan="5" class="empty-cell">没有匹配的运行中程序。</td></tr>`;
      return;
    }
    tbody.innerHTML = list
      .map((p) => {
        const labelHtml = p.label ? `<div class="sys-path-sample">${esc(p.label)}</div>` : "";
        const ramCls = p.is_high_ram ? "sys-high-ram" : "";
        const actionHtml = p.protected
          ? `<span class="sys-badge sys-badge-muted">系统/自身保护</span>`
          : `<button class="btn btn-sm" data-sys-kill-proc="${esc(p.name)}">安全退出</button>`;
        return `
          <tr>
            <td><strong>${esc(p.name)}</strong>${labelHtml}</td>
            <td style="text-align:right;font-variant-numeric:tabular-nums;">${p.count} 个</td>
            <td style="text-align:right;font-variant-numeric:tabular-nums;" class="${ramCls}">${esc(p.ram_human)}</td>
            <td style="text-align:right;font-variant-numeric:tabular-nums;">${Number(p.cpu_sec || 0).toLocaleString()} s</td>
            <td style="text-align:center;">${actionHtml}</td>
          </tr>
        `;
      })
      .join("");
  }

  async function loadProcesses() {
    const btn = $("#btnSysRefreshProcs");
    btn.disabled = true;
    btn.textContent = "刷新中...";
    try {
      const res = await api("/api/sys/processes");
      if (res.overview) renderOverview(res.overview);
      sysState.procs = res.apps || [];
      $("#sysProcSummaryText").textContent = `当前系统共 ${res.total_process_count || 0} 个进程，已按软件聚合展示内存 TOP ${sysState.procs.length}（标橙为 ≥500 MB 大户）。`;
      renderProcesses();
    } catch (err) {
      showToast(`读取进程列表失败：${err.message}`, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "刷新进程排行";
    }
  }

  async function trimMemory(triggerBtn) {
    const oldText = triggerBtn.textContent;
    triggerBtn.disabled = true;
    triggerBtn.textContent = "整理内存中...";
    try {
      const res = await api("/api/sys/memory/trim", "POST", {});
      if (res.overview) renderOverview(res.overview);
      showToast(`已整理 ${res.trimmed_count} 个进程工作集，释放约 ${res.freed_mb} MB 空闲内存`, "success");
      if (sysState.activeView === "proc") {
        await loadProcesses();
      }
    } catch (err) {
      showToast(`内存整理失败：${err.message}`, "error");
    } finally {
      triggerBtn.disabled = false;
      triggerBtn.textContent = oldText;
    }
  }

  // ---------------- 3. Startup Items Manager ----------------
  function renderStartupItems() {
    const tbody = $("#sysStartupTableBody");
    const kw = ($("#filterSysStartupKw")?.value || "").trim().toLowerCase();
    const scope = $("#filterSysStartupScope")?.value || "all";
    const list = sysState.startupItems.filter((it) => {
      if (scope !== "all" && it.scope !== scope) return false;
      if (kw && !`${it.name} ${it.command} ${it.scope_label}`.toLowerCase().includes(kw)) return false;
      return true;
    });
    if (!list.length) {
      tbody.innerHTML = `<tr><td colspan="4" class="empty-cell">未检测到匹配的开机自启项。</td></tr>`;
      return;
    }
    tbody.innerHTML = list
      .map((it) => {
        const idx = sysState.startupItems.indexOf(it);
        const selfTag = it.is_self ? ` <span class="sys-badge sys-badge-ok">自家工具</span>` : "";
        const customTag = it.is_custom ? ` <span class="sys-badge sys-badge-warn">手工添加</span>` : "";
        const statusBadge = it.enabled
          ? `<span class="sys-badge sys-badge-ok">已启用</span>`
          : `<span class="sys-badge sys-badge-muted">已禁用（防复活锁）</span>`;
        const uacTip = it.needs_admin ? " (UAC)" : "";
        let actionHtml = `<span class="sys-badge sys-badge-muted">只读</span>`;
        if (it.can_toggle) {
          const toggleBtn = it.enabled
            ? `<button class="btn btn-sm" data-sys-startup-idx="${idx}" data-enable="0">禁用自启${uacTip}</button>`
            : `<button class="btn btn-sm btn-primary" data-sys-startup-idx="${idx}" data-enable="1">一键恢复${uacTip}</button>`;
          const delBtn = it.can_delete
            ? ` <button class="btn btn-sm" data-sys-startup-del="${esc(it.name)}" title="彻底移除该自启条目">移除</button>`
            : "";
          actionHtml = toggleBtn + delBtn;
        }
        return `
          <tr>
            <td><strong>${esc(it.name)}</strong>${selfTag}${customTag}</td>
            <td><div>${statusBadge}</div><div class="sys-path-sample">${esc(it.scope_label)}</div></td>
            <td style="word-break:break-all;font-size:12.5px;color:var(--text-muted);">${esc(it.command)}</td>
            <td style="text-align:center;white-space:nowrap;">${actionHtml}</td>
          </tr>
        `;
      })
      .join("");
  }

  async function loadStartupItems() {
    const btn = $("#btnSysRefreshStartup");
    btn.disabled = true;
    btn.textContent = "刷新中...";
    try {
      const res = await api("/api/sys/startup");
      sysState.startupItems = res.items || [];
      renderStartupItems();
    } catch (err) {
      showToast(`读取开机自启失败：${err.message}`, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "刷新自启列表";
    }
  }

  function openAddStartupModal() {
    $("#addStartupPath").value = "";
    $("#addStartupName").value = "";
    $("#addStartupArgs").value = "";
    $("#addStartupModal").hidden = false;
  }

  async function pickStartupExecutable() {
    const btn = $("#btnPickStartupExe");
    btn.disabled = true;
    try {
      const res = await api("/api/pick-file", "POST", {});
      if (res.path) {
        $("#addStartupPath").value = res.path;
        if (!$("#addStartupName").value.trim()) {
          const base = res.path.split(/[\\/]/).pop() || "";
          $("#addStartupName").value = base.replace(/\.[^.]+$/, "");
        }
      }
    } catch (err) {
      showToast(`打开文件选择器失败：${err.message}`, "error");
    } finally {
      btn.disabled = false;
    }
  }

  async function confirmAddStartup() {
    const exePath = $("#addStartupPath").value.trim();
    const name = $("#addStartupName").value.trim();
    const args = $("#addStartupArgs").value.trim();
    if (!exePath) {
      showToast("请先选择或粘贴程序文件路径", "error");
      return;
    }
    const btn = $("#btnConfirmAddStartup");
    btn.disabled = true;
    btn.textContent = "添加中...";
    try {
      const res = await api("/api/sys/startup/add", "POST", { name, path: exePath, args });
      sysState.startupItems = res.items || [];
      renderStartupItems();
      $("#addStartupModal").hidden = true;
      showToast(res.message || "已添加到开机自启", "success");
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "确认添加为开机自启";
    }
  }

  // ---------------- 4. Context Menu Cleaner ----------------
  function renderContextMenuItems() {
    const kw = ($("#filterSysCtxKw").value || "").trim().toLowerCase();
    const loc = $("#filterSysCtxLoc").value;
    const tbody = $("#sysCtxTableBody");
    const list = sysState.ctxItems.filter((it) => {
      if (loc !== "all" && !(it.location || "").includes(loc)) return false;
      if (kw && !`${it.name} ${it.key_name} ${it.detail} ${it.location}`.toLowerCase().includes(kw)) return false;
      return true;
    });
    if (!list.length) {
      tbody.innerHTML = `<tr><td colspan="5" class="empty-cell">未找到匹配的第三方右键菜单项。</td></tr>`;
      return;
    }
    tbody.innerHTML = list
      .map((it) => {
        const statusBadge = it.enabled
          ? `<span class="sys-badge sys-badge-ok">显示中</span>`
          : `<span class="sys-badge sys-badge-muted">已无损隐藏</span>`;
        const typeLabel =
          it.kind === "shellex"
            ? "COM 扩展 · 免弹窗"
            : it.needs_admin
            ? "全局菜单 · 需 UAC"
            : "用户菜单 · 免弹窗";
        const idx = sysState.ctxItems.indexOf(it);
        const btnHtml = it.enabled
          ? `<button class="btn btn-sm" data-sys-ctx-idx="${idx}" data-enable="0">隐藏禁用</button>`
          : `<button class="btn btn-sm btn-primary" data-sys-ctx-idx="${idx}" data-enable="1">一键恢复</button>`;
        return `
          <tr>
            <td><strong>${esc(it.name)}</strong><div class="sys-path-sample">${esc(it.key_name)}</div></td>
            <td>${esc(it.location)}</td>
            <td><div>${statusBadge}</div><div class="sys-path-sample">${esc(typeLabel)}</div></td>
            <td style="word-break:break-all;font-size:12px;color:var(--text-muted);">${esc(it.detail)}</td>
            <td style="text-align:center;">${btnHtml}</td>
          </tr>
        `;
      })
      .join("");
  }

  async function loadContextMenuItems() {
    const btn = $("#btnSysRefreshCtx");
    btn.disabled = true;
    btn.textContent = "扫描右键菜单中...";
    try {
      const res = await api("/api/sys/context-menu");
      sysState.ctxItems = res.items || [];
      sysState.ctxLoadedOnce = true;
      renderContextMenuItems();
    } catch (err) {
      showToast(`扫描右键菜单失败：${err.message}`, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "扫描第三方右键菜单";
    }
  }

  // ---------------- 5. Network Diagnostics & Optimizer ----------------
  function renderNetworkStatus(net) {
    if (!net) return;
    sysState.netStatus = net;
    const proxy = net.proxy || {};
    const adapters = net.adapters || [];

    if (proxy.enabled) {
      $("#sysStatNet").textContent = "代理已开启";
      $("#sysStatNetSub").textContent = proxy.server || proxy.auto_config_url || "检测到系统代理";
    } else if (adapters.length) {
      $("#sysStatNet").textContent = "直连正常";
      $("#sysStatNetSub").textContent = `${adapters[0].alias || "活跃网卡"} · ${adapters[0].link_speed || ""}`;
    } else {
      $("#sysStatNet").textContent = "待检测";
      $("#sysStatNetSub").textContent = "未检测到活跃默认网关";
    }

    const rows = [];
    rows.push({
      k: "系统代理状态",
      v: proxy.enabled
        ? `<span class="sys-badge sys-badge-warn">已开启 (${esc(proxy.server || proxy.auto_config_url || "PAC")})</span>`
        : `<span class="sys-badge sys-badge-ok">未开启（直连）</span>`,
    });
    if (!adapters.length) {
      rows.push({ k: "活跃网卡", v: "未检测到具备默认网关的活动网卡" });
    } else {
      adapters.slice(0, 2).forEach((a) => {
        rows.push({ k: `网卡 (${esc(a.alias)})`, v: `${esc(a.desc || "")} ${a.link_speed ? `· ${esc(a.link_speed)}` : ""}` });
        rows.push({ k: "本机 IP / 网关", v: `${esc(a.ipv4 || "-")}  /  网关 ${esc(a.gateway || "-")}` });
        rows.push({ k: "当前 DNS", v: esc(a.dns || "自动获取") });
      });
    }

    $("#sysNetAdapterBox").innerHTML = rows
      .map((r) => `<div class="net-kv-row"><span class="net-kv-k">${r.k}</span><span class="net-kv-v">${r.v}</span></div>`)
      .join("");
  }

  async function loadNetworkStatus() {
    try {
      const res = await api("/api/sys/network/status");
      renderNetworkStatus(res.network);
    } catch (err) {
      showToast(`读取网络状态失败：${err.message}`, "error");
    }
  }

  async function runNetworkSpeedtest() {
    const btn = $("#btnSysNetSpeedtest");
    btn.disabled = true;
    btn.textContent = "测速体检中（约 5 秒）...";
    $("#sysNetSpeedVal").textContent = "测速中...";
    $("#sysNetSpeedSub").textContent = "正在并发探测网关、DNS 与流式下载带宽（不写入本地磁盘）...";
    try {
      const res = await api("/api/sys/network/speedtest", "POST", {});
      const data = res.result || {};
      if (data.status) renderNetworkStatus(data.status);

      const sp = data.speed || {};
      if (sp.ok) {
        $("#sysNetSpeedVal").textContent = `${sp.download_mbps} Mbps`;
        $("#sysNetSpeedSub").textContent = `实测下载约 ${sp.download_mbs} MB/s（来源：${sp.source}，拉取 ${sp.transferred_mb} MB / ${sp.elapsed_sec}s）`;
      } else {
        $("#sysNetSpeedVal").textContent = "测速受阻";
        $("#sysNetSpeedSub").textContent = sp.source || "测速节点暂不可达";
      }

      const tips = data.tips || [];
      if (tips.length) {
        $("#sysNetTipsBox").innerHTML = tips.map((t) => `<div>• ${esc(t)}</div>`).join("");
        $("#sysNetTipsBox").hidden = false;
      } else {
        $("#sysNetTipsBox").hidden = true;
      }

      const probes = data.probes || [];
      $("#sysNetProbesBody").innerHTML = probes
        .map((p) => {
          let badge = `<span class="sys-badge sys-badge-danger">超时/不通</span>`;
          let msText = "-";
          if (p.ok && p.avg_ms != null) {
            msText = `${p.avg_ms} ms`;
            badge =
              p.avg_ms <= 50
                ? `<span class="sys-badge sys-badge-ok">优秀</span>`
                : p.avg_ms <= 150
                ? `<span class="sys-badge sys-badge-warn">一般</span>`
                : `<span class="sys-badge sys-badge-danger">偏慢</span>`;
          }
          return `
            <tr>
              <td><strong>${esc(p.name)}</strong></td>
              <td style="font-family:monospace;font-size:12.5px;">${esc(p.host)}</td>
              <td style="text-align:right;font-variant-numeric:tabular-nums;">${msText}</td>
              <td style="text-align:right;font-variant-numeric:tabular-nums;">${p.loss_pct ?? 100}%</td>
              <td style="text-align:center;">${badge}</td>
            </tr>
          `;
        })
        .join("");
      showToast("网络测速与连通性体检完成", "success");
    } catch (err) {
      $("#sysNetSpeedVal").textContent = "-- Mbps";
      showToast(`测速失败：${err.message}`, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "开始一键测速与体检";
    }
  }

  async function runNetOptimize(action, dnsPreset = "mixed", btnEl = null) {
    const oldText = btnEl ? btnEl.textContent : "";
    if (btnEl) {
      btnEl.disabled = true;
      btnEl.textContent = "执行中...";
    }
    try {
      const res = await api("/api/sys/network/optimize", "POST", { action, dns_preset: dnsPreset });
      if (res.status) renderNetworkStatus(res.status);
      showToast(res.message || "网络优化已完成", "success");
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      if (btnEl) {
        btnEl.disabled = false;
        btnEl.textContent = oldText;
      }
    }
  }

  // ---------------- 6. Safe Orphan Registry Cleaner ----------------
  function getFilteredRegItems() {
    const kw = ($("#filterSysRegKw")?.value || "").trim().toLowerCase();
    const cat = $("#filterSysRegCat")?.value || "all";
    return sysState.regItems.filter((it) => {
      if (cat !== "all" && it.category !== cat) return false;
      if (kw && !`${it.name} ${it.missing_target} ${it.reason} ${it.category_label}`.toLowerCase().includes(kw)) return false;
      return true;
    });
  }

  function updateCleanRegButton() {
    const btn = $("#btnSysCleanReg");
    if (!btn) return;
    const cnt = sysState.selectedRegIds.size;
    btn.disabled = cnt === 0;
    btn.textContent = `安全清理已选 (${cnt})`;
  }

  function renderOrphanRegistry() {
    const tbody = $("#sysRegTableBody");
    if (!tbody) return;
    const list = getFilteredRegItems();
    if (!list.length) {
      tbody.innerHTML = `<tr><td colspan="5" class="empty-cell">${sysState.regLoadedOnce ? "非常干净，未检测到匹配的失效注册表残留！" : "点击右上角「扫描失效注册表」检测软件卸载后的孤儿残留项。"}</td></tr>`;
      updateCleanRegButton();
      return;
    }
    tbody.innerHTML = list
      .map((it) => {
        const checked = sysState.selectedRegIds.has(it.id) ? "checked" : "";
        const permBadge = it.needs_admin
          ? `<span class="sys-badge sys-badge-warn">需 UAC</span>`
          : `<span class="sys-badge sys-badge-ok">免弹窗</span>`;
        return `
          <tr>
            <td class="col-check"><input type="checkbox" class="sys-reg-cb" data-reg-id="${esc(it.id)}" ${checked}></td>
            <td><span class="sys-badge sys-badge-muted">${esc(it.category_label)}</span></td>
            <td><strong>${esc(it.name)}</strong></td>
            <td>
              <div style="font-size:12.5px;">${esc(it.reason)}</div>
              <div class="sys-path-sample">${esc(it.missing_target)}</div>
            </td>
            <td style="text-align:center;">${permBadge}</td>
          </tr>
        `;
      })
      .join("");
    updateCleanRegButton();
  }

  async function scanOrphanRegistry() {
    const btn = $("#btnSysScanReg");
    if (!btn) return;
    btn.disabled = true;
    btn.textContent = "扫描中...";
    $("#sysRegResultBanner").hidden = true;
    try {
      const res = await api("/api/sys/registry/scan");
      const data = res.registry || {};
      sysState.regItems = data.items || [];
      sysState.regLoadedOnce = true;
      sysState.selectedRegIds = new Set(sysState.regItems.filter((it) => !it.needs_admin).map((it) => it.id));
      renderOrphanRegistry();
      showToast(`注册表扫描完成：发现 ${sysState.regItems.length} 条确定性失效残留`, "success");
    } catch (err) {
      showToast(`扫描失效注册表失败：${err.message}`, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "扫描失效注册表";
    }
  }

  async function cleanSelectedRegistry() {
    const selected = sysState.regItems.filter((it) => sysState.selectedRegIds.has(it.id));
    if (!selected.length) return;
    const admCnt = selected.filter((it) => it.needs_admin).length;
    if (
      !window.confirm(
        `确认清理已选的 ${selected.length} 条失效注册表/任务残留吗？${admCnt ? `\n（其中 ${admCnt} 项为系统级，将弹出 UAC 管理员确认）` : ""}\n清理前将自动保存标准 .reg 备份文件至 logs/ 目录，随时可双击还原。`
      )
    ) {
      return;
    }
    const btn = $("#btnSysCleanReg");
    btn.disabled = true;
    btn.textContent = "正在备份并清理...";
    try {
      const res = await api("/api/sys/registry/clean", "POST", { items: selected });
      const data = res.registry || {};
      sysState.regItems = data.items || [];
      sysState.selectedRegIds = new Set();
      renderOrphanRegistry();
      $("#sysRegResultText").textContent = res.message || "清理完成";
      $("#sysRegResultBanner").hidden = false;
      showToast(res.message || "失效注册表清理完成", "success");
    } catch (err) {
      showToast(`清理失败：${err.message}`, "error");
      updateCleanRegButton();
    }
  }

  // ---------------- Bind Events ----------------
  function bindSysEvents() {
    $$(".sys-sub-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchSysView(btn.dataset.sysview));
    });

    $("#btnSysRefreshOverview").addEventListener("click", () => {
      refreshOverview();
      if (sysState.activeView === "proc") loadProcesses();
      if (sysState.activeView === "net") loadNetworkStatus();
    });
    $("#btnSysTrimMemoryTop").addEventListener("click", (e) => trimMemory(e.currentTarget));
    $("#btnSysTrimMemory").addEventListener("click", (e) => trimMemory(e.currentTarget));

    $("#btnSysScanCaches").addEventListener("click", scanCaches);
    $("#btnSysCleanCaches").addEventListener("click", cleanSelectedCaches);
    $("#masterSysCacheCb").addEventListener("change", (e) => {
      const checked = e.target.checked;
      sysState.caches.forEach((c) => {
        if (!c.requires_admin && c.id !== "recycle_bin") {
          if (checked && c.size_bytes > 0) sysState.selectedCacheIds.add(c.id);
          else sysState.selectedCacheIds.delete(c.id);
        }
      });
      renderCaches();
    });

    $("#btnSysRefreshProcs").addEventListener("click", loadProcesses);
    $("#filterSysProcKw").addEventListener("input", renderProcesses);

    $("#btnSysRefreshStartup").addEventListener("click", loadStartupItems);
    $("#filterSysStartupKw")?.addEventListener("input", renderStartupItems);
    $("#filterSysStartupScope")?.addEventListener("change", renderStartupItems);
    $("#btnSysOpenAddStartup")?.addEventListener("click", openAddStartupModal);
    $("#btnPickStartupExe")?.addEventListener("click", pickStartupExecutable);
    $("#btnCancelAddStartup")?.addEventListener("click", () => {
      $("#addStartupModal").hidden = true;
    });
    $("#btnConfirmAddStartup")?.addEventListener("click", confirmAddStartup);
    $("#addStartupModal")?.addEventListener("click", (e) => {
      if (e.target.id === "addStartupModal") $("#addStartupModal").hidden = true;
    });

    $("#btnSysRefreshCtx").addEventListener("click", loadContextMenuItems);
    $("#filterSysCtxKw").addEventListener("input", renderContextMenuItems);
    $("#filterSysCtxLoc").addEventListener("change", renderContextMenuItems);

    $("#btnSysNetStatus").addEventListener("click", loadNetworkStatus);
    $("#btnSysNetSpeedtest").addEventListener("click", runNetworkSpeedtest);
    $("#btnSysFlushDns").addEventListener("click", (e) => runNetOptimize("flush_dns", "mixed", e.currentTarget));
    $("#btnSysClearProxy").addEventListener("click", (e) => runNetOptimize("clear_proxy", "mixed", e.currentTarget));
    $("#btnSysSetDns").addEventListener("click", (e) => runNetOptimize("set_dns", $("#selSysDnsPreset").value, e.currentTarget));
    $("#btnSysResetWinsock").addEventListener("click", (e) => {
      if (!window.confirm("确认重置 Windows Winsock 网络协议栈吗？将弹出 UAC 管理员确认，完成后建议重启电脑。")) return;
      runNetOptimize("reset_winsock", "mixed", e.currentTarget);
    });

    $("#btnSysScanReg")?.addEventListener("click", scanOrphanRegistry);
    $("#btnSysCleanReg")?.addEventListener("click", cleanSelectedRegistry);
    $("#filterSysRegKw")?.addEventListener("input", renderOrphanRegistry);
    $("#filterSysRegCat")?.addEventListener("change", renderOrphanRegistry);
    $("#masterSysRegCb")?.addEventListener("change", (e) => {
      const checked = e.target.checked;
      getFilteredRegItems().forEach((it) => {
        if (checked) sysState.selectedRegIds.add(it.id);
        else sysState.selectedRegIds.delete(it.id);
      });
      renderOrphanRegistry();
    });

    // Delegated table clicks inside #tab-empty
    const panel = $("#tab-empty");
    if (!panel) return;

    panel.addEventListener("change", (e) => {
      const cb = e.target.closest(".sys-cache-cb");
      if (cb) {
        const cid = cb.dataset.cacheId;
        if (cb.checked) sysState.selectedCacheIds.add(cid);
        else sysState.selectedCacheIds.delete(cid);
        updateCleanCacheButton();
        return;
      }
      const rcb = e.target.closest(".sys-reg-cb");
      if (rcb) {
        const rid = rcb.dataset.regId;
        if (rcb.checked) sysState.selectedRegIds.add(rid);
        else sysState.selectedRegIds.delete(rid);
        updateCleanRegButton();
      }
    });

    panel.addEventListener("click", async (e) => {
      const killBtn = e.target.closest("[data-sys-kill-proc]");
      if (killBtn) {
        const name = killBtn.dataset.sysKillProc;
        if (!window.confirm(`确认安全退出「${name}」的全部运行进程吗？\n请确保该软件中没有未保存的文档。`)) return;
        killBtn.disabled = true;
        killBtn.textContent = "退出中...";
        try {
          const res = await api("/api/sys/processes/kill", "POST", { name });
          if (res.overview) renderOverview(res.overview);
          showToast(res.message || `已退出 ${name}`, "success");
          await loadProcesses();
        } catch (err) {
          showToast(err.message, "error");
          killBtn.disabled = false;
          killBtn.textContent = "安全退出";
        }
        return;
      }

      const stBtn = e.target.closest("[data-sys-startup-idx]");
      if (stBtn) {
        const idx = Number(stBtn.dataset.sysStartupIdx);
        const item = sysState.startupItems[idx];
        if (!item) return;
        const enable = stBtn.dataset.enable === "1";
        stBtn.disabled = true;
        try {
          const res = await api("/api/sys/startup/toggle", "POST", { item, enabled: enable });
          sysState.startupItems = res.items || [];
          renderStartupItems();
          showToast(res.message || "已更新开机自启设置", "success");
        } catch (err) {
          showToast(err.message, "error");
          stBtn.disabled = false;
        }
        return;
      }

      const delStBtn = e.target.closest("[data-sys-startup-del]");
      if (delStBtn) {
        const name = delStBtn.dataset.sysStartupDel;
        if (!window.confirm(`确认彻底移除开机自启项「${name}」吗？`)) return;
        delStBtn.disabled = true;
        try {
          const res = await api("/api/sys/startup/delete", "POST", { name });
          sysState.startupItems = res.items || [];
          renderStartupItems();
          showToast(res.message || `已移除 ${name}`, "success");
        } catch (err) {
          showToast(err.message, "error");
          delStBtn.disabled = false;
        }
        return;
      }

      const ctxBtn = e.target.closest("[data-sys-ctx-idx]");
      if (ctxBtn) {
        const idx = Number(ctxBtn.dataset.sysCtxIdx);
        const item = sysState.ctxItems[idx];
        if (!item) return;
        const enable = ctxBtn.dataset.enable === "1";
        ctxBtn.disabled = true;
        try {
          const res = await api("/api/sys/context-menu/toggle", "POST", { item, enabled: enable });
          sysState.ctxItems = res.items || [];
          renderContextMenuItems();
          showToast(res.message || "已更新右键菜单设置", "success");
        } catch (err) {
          showToast(err.message, "error");
          ctxBtn.disabled = false;
        }
      }
    });
  }

  bindSysEvents();
  const tabEmpty = $("#tab-empty");
  if (tabEmpty && !tabEmpty.hidden) {
    window.onSysCleanTabActivated();
  }
})();
