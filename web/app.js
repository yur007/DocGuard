(() => {
  const PRESET_EXTS = [
    ".docx", ".doc", ".pdf",
    ".pptx", ".ppt",
    ".xlsx", ".xls",
    ".wps", ".et", ".dps",
    ".txt", ".md", ".csv"
  ];

  const state = {
    activeTab: "scan",
    activeSubview: "items",
    t1Mode: "folders",
    config: null,
    pathStatus: {},
    configDirty: false,
    plan: null,
    checkedIds: new Set(),
    // T1 Governance state
    t1SelectedPairs: new Set(),
    t1PairKeepSide: new Map(), // pair_id -> "a" | "b"
    t1PairsPage: 1,
    t1SelectedGroups: new Set(),
    t1GroupKeepIdx: new Map(), // group_id -> index
    t1GroupsPage: 1,
    // T3 Smart Adoption state
    t3RecsMap: new Map(), // source path -> recommendation object
    t3TargetDirMap: new Map(), // source path -> chosen target_dir
    t3SelectedPaths: new Set(),
    t3Page: 1,
    // Empty dirs state
    emptyDirs: [],
    emptySelectedPaths: new Set(),
    emptyScannedOnce: false,
    // Semantic search state
    searchPollTimer: null,
    lastExtractResult: null,
    applyModalMode: "standard", // "standard" | "t1" | "t3_adopt" | "empty_clean"
    history: [],
    pendingUndoManifest: null,
    busy: false
  };

  // Helpers
  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function formatSize(bytes) {
    let n = Number(bytes || 0);
    if (n < 1024) return `${n} B`;
    for (const unit of ["KB", "MB", "GB"]) {
      n /= 1024;
      if (n < 1024) return `${n.toFixed(2)} ${unit}`;
    }
    return `${(n / 1024).toFixed(2)} TB`;
  }

  let toastTimer = null;
  function showToast(msg, type = "info") {
    const el = $("#toast");
    el.textContent = msg;
    el.className = `toast ${type === "error" ? "error" : type === "success" ? "success" : ""}`;
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.hidden = true; }, type === "error" ? 7500 : 4500);
  }

  async function api(url, method = "GET", body = null) {
    const opts = { method, headers: {} };
    if (body !== null) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(url, opts);
    const data = await res.json();
    if (!res.ok || !data.ok) {
      throw new Error(data.error || `请求失败 (${res.status})`);
    }
    return data;
  }

  function setDirty(flag) {
    state.configDirty = flag;
    $("#configDirtyDot").hidden = !flag;
  }

  // Tabs
  function switchTab(tab) {
    state.activeTab = tab;
    $$(".nav-tab").forEach((btn) => {
      const isActive = btn.dataset.tab === tab;
      btn.classList.toggle("active", isActive);
      btn.setAttribute("aria-selected", String(isActive));
    });
    $$(".tab-panel").forEach((panel) => {
      panel.hidden = panel.id !== `tab-${tab}`;
    });
    if (tab === "history") {
      loadHistory();
    } else if (tab === "search") {
      loadSearchStatus();
    } else if (tab === "empty" && typeof window.onSysCleanTabActivated === "function") {
      window.onSysCleanTabActivated();
    }
  }

  function switchSubview(subview) {
    state.activeSubview = subview;
    $$(".seg-btn[data-subview]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.subview === subview);
    });
    $("#subview-items").hidden = subview !== "items";
    $("#subview-warnings").hidden = subview !== "warnings";
    $("#subview-orphans").hidden = subview !== "orphans";
    $("#itemsActionGroup").hidden = subview !== "items";
  }

  function switchT1Mode(mode) {
    state.t1Mode = mode;
    $$(".t1-mode-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.t1Mode === mode);
    });
    $("#t1-mode-folders").hidden = mode !== "folders";
    $("#t1-mode-files").hidden = mode !== "files";
    updateT1ActionButton();
  }

  // Load initial data
  async function init() {
    bindEvents();
    const initialHash = (window.location.hash || "").replace(/^#/, "").trim();
    if (initialHash === "sys") {
      switchTab("empty");
    } else if (["scan", "search", "empty", "config", "history"].includes(initialHash)) {
      switchTab(initialHash);
    }
    window.addEventListener("hashchange", () => {
      const h = (window.location.hash || "").replace(/^#/, "").trim();
      if (h === "sys") {
        switchTab("empty");
      } else if (["scan", "search", "empty", "config", "history"].includes(h)) {
        switchTab(h);
      }
    });
    try {
      const [cfgRes, planRes, histRes] = await Promise.all([
        api("/api/config"),
        api("/api/plan"),
        api("/api/history")
      ]);
      state.config = cfgRes.config;
      state.pathStatus = cfgRes.path_status || {};
      renderConfig();

      state.history = histRes.history || [];
      renderHistory();

      if (planRes.plan) {
        applyPlanToState(planRes.plan);
      } else {
        renderPlan();
      }
    } catch (err) {
      showToast(`初始化失败：${err.message}`, "error");
    }
  }

  function applyPlanToState(plan) {
    state.plan = plan;
    state.checkedIds = new Set();
    if (plan && Array.isArray(plan.items)) {
      for (const it of plan.items) {
        if (it.default_checked) {
          state.checkedIds.add(it.id);
        }
      }
    }
    state.t1SelectedPairs = new Set();
    state.t1PairKeepSide = new Map();
    state.t1PairsPage = 1;
    for (const pair of (plan?.t1_folder_pairs || [])) {
      state.t1PairKeepSide.set(pair.pair_id, pair.recommended_keep || "a");
    }
    state.t1SelectedGroups = new Set();
    state.t1GroupKeepIdx = new Map();
    state.t1GroupsPage = 1;
    for (const g of (plan?.t1_internal_warnings || [])) {
      if (g.group_id != null) {
        state.t1GroupKeepIdx.set(g.group_id, Number(g.recommended_keep_index || 0));
      }
    }
    const validOrphanSet = new Set((plan?.t3_orphans || []).map((o) => o.path));
    for (const p of Array.from(state.t3SelectedPaths)) {
      if (!validOrphanSet.has(p)) state.t3SelectedPaths.delete(p);
    }
    state.t3Page = 1;
    rebuildExtFilterOptions();
    renderPlan();
  }

  // Filter items
  function getFilteredItems() {
    if (!state.plan || !Array.isArray(state.plan.items)) return [];
    const kw = ($("#filterKeyword").value || "").trim().toLowerCase();
    const eng = $("#filterEngine").value;
    const ext = $("#filterExt").value;
    const chk = $("#filterChecked").value;
    const sort = $("#filterSort").value;

    let list = state.plan.items.filter((it) => {
      if (eng !== "all" && it.engine !== eng) return false;
      if (ext !== "all" && (it.ext || "").toLowerCase() !== ext) return false;
      const isChecked = state.checkedIds.has(it.id);
      if (chk === "checked" && !isChecked) return false;
      if (chk === "unchecked" && isChecked) return false;
      if (kw) {
        const hay = `${it.filename || ""} ${it.source || ""} ${it.target || ""} ${it.reason || ""}`.toLowerCase();
        if (!hay.includes(kw)) return false;
      }
      return true;
    });

    if (sort === "size_desc") {
      list = [...list].sort((a, b) => (b.size || 0) - (a.size || 0));
    } else if (sort === "name_asc") {
      list = [...list].sort((a, b) => (a.filename || "").localeCompare(b.filename || "", "zh-CN"));
    }
    return list;
  }

  function rebuildExtFilterOptions() {
    const sel = $("#filterExt");
    const prev = sel.value;
    const exts = new Set();
    if (state.plan && Array.isArray(state.plan.items)) {
      state.plan.items.forEach((it) => {
        if (it.ext) exts.add(it.ext.toLowerCase());
      });
    }
    const sorted = Array.from(exts).sort();
    sel.innerHTML = `<option value="all">全部文件类型</option>` +
      sorted.map((e) => `<option value="${esc(e)}">${esc(e)}</option>`).join("");
    if (sorted.includes(prev)) sel.value = prev;
  }

  function updateCheckedStats() {
    const items = state.plan?.items || [];
    let count = 0;
    let bytes = 0;
    for (const it of items) {
      if (state.checkedIds.has(it.id)) {
        count++;
        bytes += Number(it.size || 0);
      }
    }
    $("#statChecked").textContent = String(count);
    $("#statCheckedSize").textContent = `预计整理 ${formatSize(bytes)}`;
    const btn = $("#btnOpenApplyModal");
    btn.textContent = `执行安全移动 (${count})`;
    btn.disabled = count === 0 || state.busy;
  }

  function renderPlan() {
    const plan = state.plan;
    if (!plan) {
      $("#missingRootsBanner").hidden = true;
      $("#statTotal").textContent = "-";
      $("#statTierDetail").textContent = "T1 - / T2 - / T3 -";
      $("#statVersion").textContent = "-";
      $("#statDedup").textContent = "-";
      $("#statTime").textContent = "尚未体检";
      $("#statProtections").textContent = "T1 提醒 0 · T3 孤本 0";
      $("#cntItems").textContent = "0";
      $("#cntWarnings").textContent = "0";
      $("#cntOrphans").textContent = "0";
      updateCheckedStats();
      return;
    }

    const items = plan.items || [];
    const warnings = plan.t1_internal_warnings || [];
    const orphans = plan.t3_orphans || [];
    const missing = plan.missing_roots || [];
    const stats = plan.stats || {};

    if (missing.length > 0) {
      $("#missingRootsBanner").hidden = false;
      $("#missingRootsText").textContent = `以下配置目录未找到（已自动跳过）：${missing.join("、")}`;
    } else {
      $("#missingRootsBanner").hidden = true;
    }

    const verCount = items.filter((i) => i.engine === "version_archive").length;
    const dedupCount = items.filter((i) => i.engine === "authority_dedup").length;

    $("#statTotal").textContent = String(stats.total_scanned ?? 0);
    $("#statTierDetail").textContent = `T1 ${stats.t1_count ?? 0} / T2 ${stats.t2_count ?? 0} / T3 ${stats.t3_count ?? 0}`;
    $("#statVersion").textContent = String(verCount);
    $("#statDedup").textContent = String(dedupCount);
    $("#statTime").textContent = plan.generated_at || "-";
    $("#statProtections").textContent = `T1 提醒 ${warnings.length} · T3 孤本 ${orphans.length}`;

    $("#cntItems").textContent = String(items.length);
    $("#cntWarnings").textContent = String(warnings.length);
    $("#cntOrphans").textContent = String(orphans.length);

    renderItemsTable();
    renderWarningsTable(warnings);
    renderOrphansTable(orphans);
    updateCheckedStats();
  }

  function renderItemsTable() {
    const tbody = $("#itemsTableBody");
    const total = state.plan?.items?.length || 0;
    const filtered = getFilteredItems();
    $("#filteredCountText").textContent = `显示 ${filtered.length} / ${total} 条`;

    const master = $("#masterCheckbox");
    if (filtered.length > 0 && filtered.every((it) => state.checkedIds.has(it.id))) {
      master.checked = true;
      master.indeterminate = false;
    } else if (filtered.some((it) => state.checkedIds.has(it.id))) {
      master.checked = false;
      master.indeterminate = true;
    } else {
      master.checked = false;
      master.indeterminate = false;
    }

    if (filtered.length === 0) {
      tbody.innerHTML = `<tr><td colspan="5" class="empty-cell">${
        total === 0 ? "未发现需要归档或去重的文档，目录非常整洁。" : "当前筛选条件下没有匹配的条目。"
      }</td></tr>`;
      return;
    }

    tbody.innerHTML = filtered.map((it) => {
      const checked = state.checkedIds.has(it.id) ? "checked" : "";
      const typeHtml = it.engine === "version_archive"
        ? `<span class="status-cell status-ver">版本冷归档</span>`
        : `<span class="status-cell status-dedup">权重去重</span>`;
      const noteHtml = it.is_annotated
        ? `<div><span class="status-cell status-note">含批注记录</span></div>`
        : "";

      return `
        <tr>
          <td class="col-check">
            <input type="checkbox" class="row-cb" data-id="${it.id}" ${checked}>
          </td>
          <td class="col-type">${typeHtml}${noteHtml}</td>
          <td class="col-src">
            <div class="file-name">
              <span>${esc(it.filename || "")}</span>
              <button class="btn-link" data-open-path="${esc(it.source)}">定位文件</button>
            </div>
            <div class="file-path">${esc(it.source)}</div>
            <div class="reason-text">${esc(it.reason)}</div>
          </td>
          <td class="col-dst">
            <div class="dst-path">${esc(it.target)}</div>
          </td>
          <td class="col-size">${formatSize(it.size)}</td>
        </tr>
      `;
    }).join("");
  }

  function getT1PairsPageSize(totalLen) {
    const val = $("#filterFolderPageSize")?.value || "50";
    if (val === "all") return Math.max(1, totalLen);
    return Number(val) || 50;
  }

  function getT1GroupsPageSize(totalLen) {
    const val = $("#filterT1FilePageSize")?.value || "50";
    if (val === "all") return Math.max(1, totalLen);
    return Number(val) || 50;
  }

  function getFilteredFolderPairs() {
    const all = state.plan?.t1_folder_pairs || [];
    const kw = ($("#filterFolderKw")?.value || "").trim().toLowerCase();
    const sub = $("#filterFolderSubset")?.value || "all";
    return all.filter((p) => {
      const hasSubset = p.is_a_subset || p.is_b_subset;
      if (sub === "subset" && !hasSubset) return false;
      if (sub === "partial" && hasSubset) return false;
      if (kw) {
        const hay = `${p.dir_a} ${p.dir_b} ${p.recommend_reason || ""}`.toLowerCase();
        if (!hay.includes(kw)) return false;
      }
      return true;
    });
  }

  function getFilteredT1FileGroups() {
    const all = state.plan?.t1_internal_warnings || [];
    const kw = ($("#filterT1FileKw")?.value || "").trim().toLowerCase();
    const kind = $("#filterT1FileKind")?.value || "all";
    const sort = $("#filterT1FileSort")?.value || "size_desc";
    let list = all.filter((g) => {
      if (kind !== "all" && g.kind !== kind) return false;
      if (kw) {
        const hay = `${(g.paths || []).join(" ")} ${g.recommend_summary || ""}`.toLowerCase();
        if (!hay.includes(kw)) return false;
      }
      return true;
    });
    if (sort === "size_desc") {
      list = [...list].sort((a, b) => (b.size || 0) - (a.size || 0));
    }
    return list;
  }

  function collectPendingT1Quarantine() {
    const sources = new Set();
    const reasonMap = {};
    let totalBytes = 0;

    if (state.t1Mode === "folders") {
      const pairs = state.plan?.t1_folder_pairs || [];
      for (const p of pairs) {
        if (!state.t1SelectedPairs.has(p.pair_id)) continue;
        const keep = state.t1PairKeepSide.get(p.pair_id) || p.recommended_keep || "a";
        const dropFiles = keep === "a" ? (p.files_b || []) : (p.files_a || []);
        const keepDir = keep === "a" ? p.dir_a : p.dir_b;
        const avgSize = dropFiles.length > 0 ? Math.round((p.dup_size || 0) / dropFiles.length) : 0;
        for (const f of dropFiles) {
          if (!sources.has(f)) {
            sources.add(f);
            reasonMap[f] = `T1重复目录对隔离（保留主目录：${keepDir}）`;
            totalBytes += avgSize;
          }
        }
      }
    } else {
      const groups = state.plan?.t1_internal_warnings || [];
      for (const g of groups) {
        if (!state.t1SelectedGroups.has(g.group_id)) continue;
        const files = g.files || [];
        if (files.length < 2) continue;
        const keepIdx = state.t1GroupKeepIdx.get(g.group_id) ?? Number(g.recommended_keep_index || 0);
        const safeKeepIdx = keepIdx >= 0 && keepIdx < files.length ? keepIdx : 0;
        const keepFile = files[safeKeepIdx];
        files.forEach((f, idx) => {
          if (idx !== safeKeepIdx && !sources.has(f.path)) {
            sources.add(f.path);
            reasonMap[f.path] = `T1同内容重复隔离（保留主本：${keepFile.filename}）`;
            totalBytes += Number(g.size || 0);
          }
        });
      }
    }
    return { sources: Array.from(sources), reasonMap, totalBytes };
  }

  function updateT1ActionButton() {
    const btn = $("#btnApplyT1");
    if (!btn) return;
    const { sources } = collectPendingT1Quarantine();
    btn.textContent = `将已选冗余移入隔离区 (${sources.length})`;
    btn.disabled = sources.length === 0 || state.busy;
  }

  function renderWarningsTable(warnings) {
    const pairs = state.plan?.t1_folder_pairs || [];
    $("#cntFolderPairs").textContent = String(pairs.length);
    $("#cntT1FileGroups").textContent = String((warnings || []).length);
    renderFolderPairs();
    renderT1FileGroups();
    updateT1ActionButton();
  }

  function renderFolderPairs() {
    const container = $("#folderPairsContainer");
    const pager = $("#folderPairsPager");
    const filtered = getFilteredFolderPairs();
    const total = state.plan?.t1_folder_pairs?.length || 0;
    const pageSize = getT1PairsPageSize(filtered.length);
    const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
    if (state.t1PairsPage > totalPages) state.t1PairsPage = totalPages;
    const start = (state.t1PairsPage - 1) * pageSize;
    const pageItems = filtered.slice(start, start + pageSize);

    $("#folderPairsInfo").textContent = `显示 ${pageItems.length} / 筛选 ${filtered.length} 组（共 ${total} 组 · 已选 ${state.t1SelectedPairs.size} 组）`;
    const btnAllPairs = $("#btnCheckAllFilteredPairs");
    if (btnAllPairs) btnAllPairs.textContent = `勾选全部筛选结果 (${filtered.length})`;

    if (pageItems.length === 0) {
      container.innerHTML = `<div class="empty-cell">当前条件下没有重复文件夹对。</div>`;
      pager.hidden = true;
      return;
    }

    container.innerHTML = pageItems.map((p) => {
      const selected = state.t1SelectedPairs.has(p.pair_id);
      const keep = state.t1PairKeepSide.get(p.pair_id) || p.recommended_keep || "a";
      const subsetTag = (p.is_a_subset || p.is_b_subset)
        ? `<span class="status-cell status-dedup">含 100% 冗余子集</span>`
        : `<span class="status-cell status-ver">部分重合（保护独有项）</span>`;

      const samplesHtml = (p.sample_pairs || []).map((sp) => `
        <tr>
          <td class="col-src">${esc(sp.name_a)}</td>
          <td class="col-dst">${esc(sp.name_b)}</td>
          <td class="col-size">${formatSize(sp.size)}</td>
        </tr>
      `).join("");

      return `
        <div class="pair-card ${selected ? "selected" : ""}">
          <div class="pair-head">
            <div class="pair-head-left">
              <input type="checkbox" class="pair-cb" data-pair-id="${p.pair_id}" ${selected ? "checked" : ""}>
              ${subsetTag}
              <strong>共同重复 ${p.dup_count} 份（${formatSize(p.dup_size)}）</strong>
              <span class="pair-meta-text">· ${esc(p.recommend_reason || "")}</span>
            </div>
            <button class="btn-link" data-toggle-pair-samples="${p.pair_id}">查看重复文件明细</button>
          </div>
          <div class="pair-grid">
            <div class="pair-side ${keep === "a" ? "keep-side" : "drop-side"}">
              <div class="pair-side-top">
                <label class="keep-radio-label">
                  <input type="radio" name="pair-keep-${p.pair_id}" class="pair-keep-radio" data-pair-id="${p.pair_id}" value="a" ${keep === "a" ? "checked" : ""}>
                  <span>${keep === "a" ? "保留左侧目录（不动）" : `将左侧 ${p.dup_count} 份重复移入隔离区`}</span>
                </label>
                <button class="btn-link" data-open-path="${esc(p.dir_a)}">打开目录</button>
              </div>
              <div class="pair-dir-path">${esc(p.dir_a)}</div>
              <div class="pair-stats-row">
                <span>目录总文档 ${p.a_total} 份</span>
                <span>重复 ${p.dup_count} 份</span>
                <span>${p.is_a_subset ? "独有 0 份（100% 冗余）" : `独有 ${p.a_unique} 份（原位保护）`}</span>
              </div>
            </div>
            <div class="pair-side ${keep === "b" ? "keep-side" : "drop-side"}">
              <div class="pair-side-top">
                <label class="keep-radio-label">
                  <input type="radio" name="pair-keep-${p.pair_id}" class="pair-keep-radio" data-pair-id="${p.pair_id}" value="b" ${keep === "b" ? "checked" : ""}>
                  <span>${keep === "b" ? "保留右侧目录（不动）" : `将右侧 ${p.dup_count} 份重复移入隔离区`}</span>
                </label>
                <button class="btn-link" data-open-path="${esc(p.dir_b)}">打开目录</button>
              </div>
              <div class="pair-dir-path">${esc(p.dir_b)}</div>
              <div class="pair-stats-row">
                <span>目录总文档 ${p.b_total} 份</span>
                <span>重复 ${p.dup_count} 份</span>
                <span>${p.is_b_subset ? "独有 0 份（100% 冗余）" : `独有 ${p.b_unique} 份（原位保护）`}</span>
              </div>
            </div>
          </div>
          <div class="pair-samples" id="pair-samples-${p.pair_id}" hidden>
            <div class="table-wrap">
              <table class="data-table">
                <thead>
                  <tr><th>左侧文件名</th><th>右侧对应文件名</th><th class="col-size">大小</th></tr>
                </thead>
                <tbody>${samplesHtml}</tbody>
              </table>
            </div>
          </div>
        </div>
      `;
    }).join("");

    if (totalPages > 1) {
      pager.hidden = false;
      pager.innerHTML = `
        <button class="btn btn-sm" data-pairs-page="${state.t1PairsPage - 1}" ${state.t1PairsPage <= 1 ? "disabled" : ""}>上一页</button>
        <span>第 ${state.t1PairsPage} / ${totalPages} 页</span>
        <button class="btn btn-sm" data-pairs-page="${state.t1PairsPage + 1}" ${state.t1PairsPage >= totalPages ? "disabled" : ""}>下一页</button>
      `;
    } else {
      pager.hidden = true;
    }
  }

  function renderT1FileGroups() {
    const container = $("#t1FileGroupsContainer");
    const pager = $("#t1FileGroupsPager");
    const filtered = getFilteredT1FileGroups();
    const total = state.plan?.t1_internal_warnings?.length || 0;
    const pageSize = getT1GroupsPageSize(filtered.length);
    const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
    if (state.t1GroupsPage > totalPages) state.t1GroupsPage = totalPages;
    const start = (state.t1GroupsPage - 1) * pageSize;
    const pageItems = filtered.slice(start, start + pageSize);

    $("#t1FileGroupsInfo").textContent = `显示 ${pageItems.length} / 筛选 ${filtered.length} 组（共 ${total} 组 · 已选 ${state.t1SelectedGroups.size} 组）`;
    const btnAllGroups = $("#btnCheckAllFilteredT1Groups");
    if (btnAllGroups) btnAllGroups.textContent = `勾选全部筛选结果 (${filtered.length})`;

    if (pageItems.length === 0) {
      container.innerHTML = `<div class="empty-cell">当前条件下没有匹配的 T1 重复文件组。</div>`;
      pager.hidden = true;
      return;
    }

    container.innerHTML = pageItems.map((g) => {
      const selected = state.t1SelectedGroups.has(g.group_id);
      const keepIdx = state.t1GroupKeepIdx.get(g.group_id) ?? Number(g.recommended_keep_index || 0);
      const kindTag = g.kind === "same_dir_diff_name"
        ? `<span class="status-cell status-dedup">同目录异名</span>`
        : `<span class="status-cell status-ver">跨目录重复</span>`;

      const filesHtml = (g.files || []).map((f, idx) => {
        const isKeep = idx === keepIdx;
        const reasonStr = (f.reasons && f.reasons.length) ? f.reasons.join(" · ") : `评分 ${f.score}`;
        return `
          <div class="t1-file-row ${isKeep ? "is-keeper" : ""}">
            <label class="t1-file-main">
              <input type="radio" name="t1-keep-${g.group_id}" class="t1-group-keep-radio" data-group-id="${g.group_id}" value="${idx}" ${isKeep ? "checked" : ""}>
              <div class="t1-file-info">
                <div class="t1-file-title">
                  <span class="status-cell ${isKeep ? "status-ok" : "status-miss"}">${isKeep ? "保留主本" : "移入隔离区"}</span>
                  <span>${esc(f.filename)}</span>
                </div>
                <div class="t1-file-path">${esc(f.path)}</div>
                <div class="reason-text">${esc(reasonStr)}（权威分 ${f.score}）</div>
              </div>
            </label>
            <button class="btn-link" data-open-path="${esc(f.path)}">定位文件</button>
          </div>
        `;
      }).join("");

      return `
        <div class="t1-group-card ${selected ? "selected" : ""}">
          <div class="t1-group-head">
            <div class="t1-group-head-left">
              <input type="checkbox" class="t1-group-cb" data-group-id="${g.group_id}" ${selected ? "checked" : ""}>
              ${kindTag}
              <code>${esc(g.sha256)}</code>
              <span class="pair-meta-text">${formatSize(g.size)} · ${(g.files || []).length} 份副本</span>
            </div>
            <span class="pair-meta-text">${esc(g.recommend_summary || "")}</span>
          </div>
          <div class="t1-file-rows">${filesHtml}</div>
        </div>
      `;
    }).join("");

    if (totalPages > 1) {
      pager.hidden = false;
      pager.innerHTML = `
        <button class="btn btn-sm" data-groups-page="${state.t1GroupsPage - 1}" ${state.t1GroupsPage <= 1 ? "disabled" : ""}>上一页</button>
        <span>第 ${state.t1GroupsPage} / ${totalPages} 页</span>
        <button class="btn btn-sm" data-groups-page="${state.t1GroupsPage + 1}" ${state.t1GroupsPage >= totalPages ? "disabled" : ""}>下一页</button>
      `;
    } else {
      pager.hidden = true;
    }
  }

  function getOrphanPageSize(totalLen) {
    const val = $("#filterOrphanPageSize")?.value || "50";
    if (val === "all") return Math.max(1, totalLen);
    return Number(val) || 50;
  }

  function getFilteredOrphans() {
    const orphans = state.plan?.t3_orphans || [];
    const kw = ($("#filterOrphanKeyword")?.value || "").trim().toLowerCase();
    const matchMode = $("#filterOrphanMatch")?.value || "all";
    return orphans.filter((o) => {
      const targetDir = state.t3TargetDirMap.get(o.path) || "";
      if (matchMode === "matched" && !targetDir) return false;
      if (matchMode === "unmatched" && targetDir) return false;
      if (kw) {
        const hay = `${o.path} ${targetDir}`.toLowerCase();
        if (!hay.includes(kw)) return false;
      }
      return true;
    });
  }

  function updateAdoptT3Button() {
    const btn = $("#btnAdoptT3");
    if (!btn) return;
    let validCnt = 0;
    for (const p of state.t3SelectedPaths) {
      if (state.t3TargetDirMap.get(p)) validCnt++;
    }
    btn.textContent = `收编已选孤本至 T1 (${validCnt})`;
    btn.disabled = validCnt === 0 || state.busy;
  }

  function renderOrphansTable(orphans) {
    const tbody = $("#orphansTableBody");
    const pager = $("#orphansPager");
    const filtered = getFilteredOrphans();
    const total = (orphans || []).length;
    const pageSize = getOrphanPageSize(filtered.length);
    const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
    if (state.t3Page > totalPages) state.t3Page = totalPages;
    const start = (state.t3Page - 1) * pageSize;
    const pageItems = filtered.slice(start, start + pageSize);

    const matchedFiltered = filtered.filter((o) => Boolean(state.t3TargetDirMap.get(o.path)));
    $("#orphanCountText").textContent = `显示 ${pageItems.length} / 筛选 ${filtered.length} 份（共 ${total} 份 · 已勾选 ${state.t3SelectedPaths.size} 份）`;
    const btnAllMatched = $("#btnCheckAllMatchedOrphans");
    if (btnAllMatched) btnAllMatched.textContent = `勾选全部有目标项 (${matchedFiltered.length})`;

    const master = $("#masterOrphanCb");
    const pageEligible = pageItems.filter((o) => Boolean(state.t3TargetDirMap.get(o.path)));
    if (master) {
      if (pageEligible.length > 0 && pageEligible.every((o) => state.t3SelectedPaths.has(o.path))) {
        master.checked = true;
        master.indeterminate = false;
      } else if (pageEligible.some((o) => state.t3SelectedPaths.has(o.path))) {
        master.checked = false;
        master.indeterminate = true;
      } else {
        master.checked = false;
        master.indeterminate = false;
      }
    }

    if (pageItems.length === 0) {
      tbody.innerHTML = `<tr><td colspan="5" class="empty-cell">暂无匹配的 T3 孤本文件。</td></tr>`;
      pager.hidden = true;
      updateAdoptT3Button();
      return;
    }

    tbody.innerHTML = pageItems.map((o) => {
      const p = o.path;
      const rec = state.t3RecsMap.get(p);
      const suggestions = rec?.suggestions || [];
      const chosen = state.t3TargetDirMap.get(p) || "";
      const checked = state.t3SelectedPaths.has(p) && chosen ? "checked" : "";
      const fn = p.split(/[\\/]/).pop() || p;

      const options = [];
      options.push(`<option value="">-- 请选择或浏览指定收编目录 --</option>`);
      const seenDirs = new Set();
      for (const s of suggestions) {
        seenDirs.add(s.dir);
        const kwText = s.matched && s.matched.length ? ` [命中:${s.matched.join(",")}]` : "";
        options.push(`<option value="${esc(s.dir)}" ${chosen === s.dir ? "selected" : ""}>${esc(s.dir)}${esc(kwText)}</option>`);
      }
      if (chosen && !seenDirs.has(chosen)) {
        options.push(`<option value="${esc(chosen)}" selected>${esc(chosen)} [手动指定]</option>`);
      }

      const activeSug = suggestions.find((s) => s.dir === chosen);
      const hintHtml = activeSug
        ? `<div class="reason-text">${esc(activeSug.reason || `推荐依据：命中关键词「${(activeSug.matched || []).join("、")}」（匹配分 ${activeSug.score}）`)}</div>`
        : chosen
          ? `<div class="reason-text">已手动指定目标目录</div>`
          : `<div class="reason-text">暂无高置信度推荐（可手动“选目录”，或先在「语义检索」页完成建库再重新推荐）</div>`;

      return `
        <tr>
          <td class="col-check">
            <input type="checkbox" class="orphan-cb" data-orphan-path="${esc(p)}" ${checked} ${chosen ? "" : "disabled"}>
          </td>
          <td class="col-src">
            <div class="file-name">
              <span>${esc(fn)}</span>
              <button class="btn-link" data-open-path="${esc(p)}">定位文件</button>
            </div>
            <div class="file-path">${esc(p)}</div>
          </td>
          <td class="col-dst">
            <div class="adopt-cell">
              <div class="adopt-picker-row">
                <select class="select adopt-select" data-orphan-select="${esc(p)}">${options.join("")}</select>
                <button class="btn btn-sm" data-pick-orphan-dir="${esc(p)}">选目录</button>
              </div>
              ${hintHtml}
            </div>
          </td>
          <td>${esc(o.mtime || "-")}</td>
          <td class="col-size">${formatSize(o.size)}</td>
        </tr>
      `;
    }).join("");

    if (totalPages > 1) {
      pager.hidden = false;
      pager.innerHTML = `
        <button class="btn btn-sm" data-orphans-page="${state.t3Page - 1}" ${state.t3Page <= 1 ? "disabled" : ""}>上一页</button>
        <span>第 ${state.t3Page} / ${totalPages} 页</span>
        <button class="btn btn-sm" data-orphans-page="${state.t3Page + 1}" ${state.t3Page >= totalPages ? "disabled" : ""}>下一页</button>
      `;
    } else {
      pager.hidden = true;
    }
    updateAdoptT3Button();
  }

  async function runT3Recommend() {
    if (state.busy) return;
    const btn = $("#btnRecommendT3");
    btn.disabled = true;
    btn.textContent = "正在分析正文与相似文档...";
    try {
      const res = await api("/api/t3-recommend", "POST", {});
      const recs = res.recommendations || [];
      const eng = res.engine || "fallback_filename";
      // Clear previous auto-recommendations before applying new engine results
      state.t3RecsMap.clear();
      state.t3TargetDirMap.clear();
      state.t3SelectedPaths.clear();
      let matchedCnt = 0;
      for (const r of recs) {
        state.t3RecsMap.set(r.path, r);
        if (r.recommended_dir) {
          state.t3TargetDirMap.set(r.path, r.recommended_dir);
          matchedCnt++;
        }
      }
      const engLabel = eng === "semantic_knn"
        ? "AI 语义向量相似文档投票"
        : eng === "fulltext_knn"
          ? "全文正文相似文档投票"
          : "基础文件名匹配（建议先去「语义检索」页建库以大幅提升准确率）";
      $("#t3RecommendStatus").textContent = `引擎：${engLabel} · 为 ${matchedCnt} / ${recs.length} 份孤本找到高置信度推荐`;
      renderOrphansTable(state.plan?.t3_orphans || []);
      showToast(`分析完成（${engLabel}）：为 ${matchedCnt} 份 T3 孤本匹配到推荐目录`, "success");
    } catch (err) {
      showToast(`智能推荐失败：${err.message}`, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "智能推荐收编目录";
    }
  }

  // Empty directories cleaner
  function getFilteredEmptyDirs() {
    const kw = ($("#filterEmptyKw")?.value || "").trim().toLowerCase();
    const tier = $("#filterEmptyTier")?.value || "all";
    return (state.emptyDirs || []).filter((d) => {
      if (tier !== "all" && d.tier !== tier) return false;
      if (kw && !d.path.toLowerCase().includes(kw)) return false;
      return true;
    });
  }

  function updateCleanEmptyButton() {
    const btn = $("#btnCleanEmptyDirs");
    if (!btn) return;
    btn.textContent = `清理已选空目录 (${state.emptySelectedPaths.size})`;
    btn.disabled = state.emptySelectedPaths.size === 0 || state.busy;
  }

  function renderEmptyDirsTable() {
    const tbody = $("#emptyDirsTableBody");
    const filtered = getFilteredEmptyDirs();
    const total = (state.emptyDirs || []).length;
    const btnAll = $("#btnCheckAllEmpty");
    if (btnAll) btnAll.textContent = `勾选当前筛选 (${filtered.length})`;

    if (!state.emptyScannedOnce) {
      $("#emptyDirsInfo").textContent = "请点击右上角“扫描纯空文件夹”开始检测";
      updateCleanEmptyButton();
      return;
    }

    $("#emptyDirsInfo").textContent = `显示 ${filtered.length} / 共 ${total} 个纯空文件夹（已勾选 ${state.emptySelectedPaths.size} 个）`;

    const master = $("#masterEmptyCb");
    if (master) {
      if (filtered.length > 0 && filtered.every((d) => state.emptySelectedPaths.has(d.path))) {
        master.checked = true;
        master.indeterminate = false;
      } else if (filtered.some((d) => state.emptySelectedPaths.has(d.path))) {
        master.checked = false;
        master.indeterminate = true;
      } else {
        master.checked = false;
        master.indeterminate = false;
      }
    }

    if (filtered.length === 0) {
      tbody.innerHTML = `<tr><td colspan="4" class="empty-cell">${
        total === 0 ? "所有工作区都很整洁，未发现可清理的纯空文件夹。" : "当前筛选条件下没有匹配的空目录。"
      }</td></tr>`;
      updateCleanEmptyButton();
      return;
    }

    const tierLabels = {
      T1_core: "T1 核心区",
      T2_sync: "T2 云盘区",
      T3_cache: "T3 缓存区"
    };

    const MAX_RENDER = 500;
    const displayList = filtered.slice(0, MAX_RENDER);
    const rowsHtml = displayList.map((d) => {
      const checked = state.emptySelectedPaths.has(d.path) ? "checked" : "";
      const subNote = d.child_empty_count > 0
        ? `<div class="reason-text">其下包含 ${d.child_empty_count} 个同样为空的子目录（均不含任何文件）</div>`
        : "";
      return `
        <tr>
          <td class="col-check"><input type="checkbox" class="empty-cb" data-empty-path="${esc(d.path)}" ${checked}></td>
          <td><span class="status-cell status-ver">${esc(tierLabels[d.tier] || d.tier)}</span></td>
          <td class="col-src">
            <div>${esc(d.path)}</div>
            ${subNote}
          </td>
          <td style="text-align:center;"><button class="btn-link" data-open-path="${esc(d.path)}">打开查看</button></td>
        </tr>
      `;
    }).join("");

    const moreRow = filtered.length > MAX_RENDER
      ? `<tr><td colspan="4" class="empty-cell">当前筛选共 ${filtered.length} 个纯空文件夹，为保持流畅列表仅展示前 ${MAX_RENDER} 个；你可以切换上方“所属工作区”或搜索关键词查看，点击「勾选当前筛选」可一次性选中全部 ${filtered.length} 个。</td></tr>`
      : "";

    tbody.innerHTML = rowsHtml + moreRow;
    updateCleanEmptyButton();
  }

  async function scanEmptyDirs() {
    if (state.busy) return;
    const btn = $("#btnScanEmptyDirs");
    btn.disabled = true;
    btn.textContent = "正在扫描空目录...";
    try {
      const res = await api("/api/empty-dirs/scan", "POST", {});
      state.emptyDirs = res.empty_dirs || [];
      state.emptySelectedPaths = new Set();
      state.emptyScannedOnce = true;
      renderEmptyDirsTable();
      showToast(`扫描完成：共发现 ${state.emptyDirs.length} 个纯空文件夹`, "success");
    } catch (err) {
      showToast(`扫描空目录失败：${err.message}`, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "扫描纯空文件夹";
    }
  }

  // Semantic Search
  function cleanSnippetText(rawText) {
    let text = String(rawText || "").replace(/\r\n/g, "\n").replace(/\r/g, "\n").trim();
    // Strip redundant synthetic prefix already shown in card header
    if (text.startsWith("文件名：")) {
      const nl = text.indexOf("\n");
      text = nl >= 0 ? text.slice(nl + 1).trim() : "";
    }
    const lines = text.split("\n").map((l) => l.trim()).filter(Boolean);
    if (lines.length <= 1) return lines.join("");

    // Smartly merge broken PDF line wraps while preserving real paragraphs & numbered headings
    const headingRe = /^(?:[一二三四五六七八九十]+[、.．]|[（(][一二三四五六七八九十\d]+[）)]|\d+[、.．)]|[•·\-—]|摘要|附件|述职人|岗位|时间|地点)/;
    const endPunctRe = /[。！？；：!?;:…]$/;
    const merged = [lines[0]];
    for (let i = 1; i < lines.length; i++) {
      const prev = merged[merged.length - 1];
      const cur = lines[i];
      const isNewBlock = headingRe.test(cur) || endPunctRe.test(prev) || prev.length <= 14;
      if (isNewBlock) {
        merged.push(cur);
      } else {
        // Join CJK directly without extra space; keep space for Latin words
        const needsSpace = /[A-Za-z0-9]$/.test(prev) && /^[A-Za-z0-9]/.test(cur);
        merged[merged.length - 1] = prev + (needsSpace ? " " : "") + cur;
      }
    }
    return merged.join("\n");
  }

  function highlightSnippet(text, query, extraTerms = []) {
    let out = esc(cleanSnippetText(text));
    const baseParts = (query || "").trim().split(/\s+/).filter((p) => p.length >= 2);
    const parts = Array.from(new Set([...baseParts, ...(extraTerms || []).filter((p) => p && p.length >= 2)]));
    parts.sort((a, b) => b.length - a.length);
    for (const p of parts) {
      const safe = p.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      out = out.replace(new RegExp(safe, "gi"), (m) => `<mark>${m}</mark>`);
    }
    return out;
  }

  function renderSearchStatus(st) {
    if (!st) return;
    const modeNote = st.semantic_ready ? "AI 语义 + 全文混合就绪" : "全文关键词模式";
    $("#searchStatsLine").textContent =
      `已索引文档：${st.total_docs} 份 · 文本块：${st.total_chunks} · 语义向量：${st.vectorized_chunks} · 扫描件 PDF：${st.scanned_pdfs} · ${modeNote}`;
    $("#searchDepsBanner").hidden = Boolean(st.has_fastembed);

    const task = st.task || {};
    const running = Boolean(task.running);
    $("#btnStartFullIndex").disabled = running;
    $("#btnStartBm25Index").disabled = running;
    $("#btnStopIndex").hidden = !running;

    const btnLegacy = $("#btnBackfillLegacy");
    if (btnLegacy) {
      const legCnt = Number(st.legacy_empty_count || 0);
      btnLegacy.hidden = legCnt === 0;
      btnLegacy.disabled = running;
      btnLegacy.textContent = `补抽旧版正文 (${legCnt})`;
    }

    const card = $("#searchProgressCard");
    if (running || (task.phase && task.phase !== "idle")) {
      card.hidden = false;
      const pct = task.total > 0 ? Math.min(100, Math.round((task.processed * 100) / task.total)) : (task.phase === "done" ? 100 : 0);
      $("#searchProgressText").textContent = task.message || "正在处理...";
      $("#searchProgressPercent").textContent = `${pct}%`;
      $("#searchProgressFill").style.width = `${pct}%`;
      $("#searchProgressFile").textContent = task.current_file ? `当前文档：${task.current_file}` : "";
    } else {
      card.hidden = true;
    }

    if (running) {
      if (!state.searchPollTimer) {
        state.searchPollTimer = setInterval(loadSearchStatus, 1200);
      }
    } else if (state.searchPollTimer) {
      clearInterval(state.searchPollTimer);
      state.searchPollTimer = null;
    }
  }

  async function loadSearchStatus() {
    try {
      const res = await api("/api/search/status");
      renderSearchStatus(res.status);
    } catch (err) {
      showToast(`读取检索状态失败：${err.message}`, "error");
    }
  }

  async function startSearchIndex(bm25Only, reextractLegacy = false) {
    try {
      const res = await api("/api/search/index/start", "POST", {
        bm25_only: bm25Only,
        reextract_legacy: reextractLegacy
      });
      renderSearchStatus(res.status);
      if (res.started) {
        const msg = reextractLegacy
          ? "已启动旧版 .doc/.xls/.ppt 正文补抽（后台增量运行，可随时暂停）"
          : bm25Only
            ? "已启动极速全文建库（后台运行，可随时暂停）"
            : "已启动增量索引更新（后台运行，可随时暂停）";
        showToast(msg, "success");
      } else {
        showToast(res.message || "索引任务正在运行中", "info");
      }
    } catch (err) {
      showToast(`启动建库失败：${err.message}`, "error");
    }
  }

  async function stopSearchIndex() {
    try {
      const res = await api("/api/search/index/stop", "POST", {});
      renderSearchStatus(res.status);
      showToast("正在安全保存当前断点并暂停...", "info");
    } catch (err) {
      showToast(`暂停失败：${err.message}`, "error");
    }
  }

  async function runSemanticSearch() {
    const q = ($("#searchQueryInput")?.value || "").trim();
    if (!q) return;
    const mode = $("#searchModeSel").value;
    const ext = $("#searchExtSel").value;
    const source = $("#searchSourceSel")?.value || "";
    const rerank = $("#searchRerankCb")?.checked ? "1" : "0";
    const minRerank = $("#searchMinRerankSel")?.value || "25";
    const box = $("#searchResultsList");
    box.innerHTML = `<div class="panel empty-cell">${
      rerank === "1" ? "正在去重并运行 AI 深度精排..." : "正在本地离线检索中..."
    }</div>`;
    try {
      const url = `/api/search/query?q=${encodeURIComponent(q)}&mode=${encodeURIComponent(mode)}&ext=${encodeURIComponent(ext)}&source=${encodeURIComponent(source)}&rerank=${rerank}&min_rerank=${encodeURIComponent(minRerank)}`;
      const data = await api(url);
      const list = data.results || [];
      const hlTerms = data.highlight_terms || [];
      const synNote = (data.synonyms_used && data.synonyms_used.length)
        ? ` · 同义词扩展：${data.synonyms_used.join("、")}`
        : "";
      const dupNote = data.merged_dup_count > 0
        ? ` · 已合并 ${data.merged_dup_count} 份相同副本`
        : "";
      const filtNote = data.filtered_low_count > 0
        ? ` · 已过滤 ${data.filtered_low_count} 条低相关结果`
        : "";
      const modeText = data.mode_used === "keyword_fallback" ? "关键词全文" : data.mode_used;
      $("#searchMetaInfo").textContent = `找到 ${list.length} 份高相关文档（耗时 ${data.elapsed_ms} ms · 模式：${modeText}${synNote}${dupNote}${filtNote}）`;
      if (list.length === 0) {
        box.innerHTML = `<div class="panel empty-cell">未找到符合当前严格度的匹配文档。可尝试调低精排严格度（如切换至“均衡 ≥25%”）或更换关键词。</div>`;
        return;
      }
      box.innerHTML = list.map((r) => {
        const isAi = r.source_type === "ai_agent";
        const srcBadge = isAi
          ? `<span class="status-cell status-note">AI·${esc(r.source_label || "助手")}</span>`
          : `<span class="status-cell status-ver">T1·${esc(r.source_label || "正式区")}</span>`;
        const matchBadges = (r.match_tags || []).map((t) => `<span class="status-cell status-ok">${esc(t)}</span>`).join("");
        const rrBadge = (r.rerank_score !== null && r.rerank_score !== undefined)
          ? `<span class="status-cell status-ok">精排 ${r.rerank_score}%</span>`
          : "";
        const dups = r.duplicates || [];
        const dupHtml = dups.length > 0
          ? `<div class="dup-copies-bar">
              <div>已合并 ${dups.length} 份完全相同的副本（主卡优先保留正式区定稿）：</div>
              ${dups.map((d) => `
                <div class="dup-copy-item">
                  <span>[${d.source_type === "ai_agent" ? `AI·${esc(d.source_label || "助手")}` : `T1·${esc(d.source_label || "正式区")}`}] ${esc(d.path)}</span>
                  <button class="btn-link" data-open-path="${esc(d.path)}">定位副本</button>
                </div>
              `).join("")}
            </div>`
          : "";
        return `
        <div class="search-card">
          <div class="search-card-top">
            <div style="min-width:0;flex:1;">
              <div class="search-card-title">
                ${srcBadge}
                <span class="status-cell status-ver">${esc((r.ext || "").replace(".", "").toUpperCase() || "DOC")}</span>
                <span>${esc(r.name)}</span>
                ${matchBadges}
                ${rrBadge}
                ${r.semantic_sim !== null && r.semantic_sim !== undefined ? `<span class="status-cell status-dedup">语义 ${r.semantic_sim}%</span>` : ""}
              </div>
              <div class="search-card-path">${esc(r.path)} · 更新：${esc(r.mtime)} · ${formatSize(r.size)}</div>
            </div>
            <div class="action-group">
              <button class="btn btn-sm" data-extract-file="${esc(r.path)}">智能抽取要点</button>
              <button class="btn btn-sm" data-open-file="${esc(r.path)}">打开文件</button>
              <button class="btn btn-sm" data-open-path="${esc(r.path)}">定位文件夹</button>
            </div>
          </div>
          <div class="search-snippet" id="snippet-${r.doc_id}">${highlightSnippet(r.snippet, q, hlTerms)}</div>
          ${cleanSnippetText(r.snippet).length > 160 ? `<div class="snippet-toggle-row"><button class="btn-link" data-toggle-snippet="snippet-${r.doc_id}">展开更多片段</button></div>` : ""}
          ${dupHtml}
        </div>
      `;
      }).join("");
    } catch (err) {
      box.innerHTML = `<div class="panel empty-cell">检索出错：${esc(err.message)}</div>`;
    }
  }

  // Config rendering & collection
  function renderConfig() {
    const cfg = state.config;
    if (!cfg) return;

    ["T1_core", "T2_sync", "T3_cache"].forEach((tier) => renderTierList(tier));
    if (!Array.isArray(cfg.excluded_paths)) cfg.excluded_paths = [];
    renderExcludedPathsList();
    if (!Array.isArray(cfg.ai_agent_dirs)) cfg.ai_agent_dirs = [];
    renderAiAgentsList();

    $("#cfgQuarantineRoot").value = cfg.quarantine_root || "";
    $("#cfgArchiveFolder").value = cfg.archive_folder_name || "_历史版本归档";
    $("#cfgAnnotatedFolder").value = cfg.annotated_subfolder_name || "批注记录";

    const obs = cfg.obsidian || {};
    $("#cfgObsidianVault").value = obs.vault_path || "";
    $("#cfgObsidianSubfolder").value = obs.assets_subfolder || "03_Assets_Index";
    $("#cfgObsidianAgentSubfolder").value = obs.agent_subfolder || "04_AI_Agent_Memory";
    $("#cfgObsidianSchedule").value = String(obs.schedule_interval_min || 0);
    $("#cfgObsidianMaxFiles").value = String(obs.max_files_per_card || 80);
    $("#cfgObsidianExcerpts").checked = obs.include_excerpts !== false;
    $("#cfgObsidianAutoLink").checked = obs.auto_link_agents !== false;
    $("#cfgObsidianAutoSync").checked = Boolean(obs.auto_sync_after_apply);

    const lx = cfg.langextract || {};
    $("#cfgLxModelId").value = lx.model_id || "gemini-2.5-flash";
    $("#cfgLxModelUrl").value = lx.model_url || "";
    $("#cfgLxApiKey").value = lx.api_key || "";

    const ca = cfg.chat_archive || {};
    if ($("#cfgChatArchiveDir")) {
      $("#cfgChatArchiveDir").value = ca.archive_dir || "";
      $("#cfgChatArchiveSchedule").value = String(ca.schedule_interval_min ?? 60);
      $("#cfgChatEnAntigravity").checked = ca.enable_antigravity !== false;
      $("#cfgChatEnWorkbuddy").checked = ca.enable_workbuddy !== false;
      $("#cfgChatEnKimi").checked = ca.enable_kimi !== false;
      $("#cfgChatEnCodex").checked = ca.enable_codex !== false;
      $("#cfgChatSkipBg").checked = ca.skip_background_automations !== false;
      $("#cfgChatAutoLink").checked = ca.auto_link_projects !== false;
      loadChatArchiveStatus();
    }

    $("#cfgEnableVersion").checked = Boolean(cfg.enable_version_archive);
    $("#cfgEnableDedup").checked = Boolean(cfg.enable_authority_dedup);
    $("#cfgKeepDocxPdf").checked = Boolean(cfg.keep_latest_docx_and_pdf_together);

    renderExtGrid();

    $("#cfgExcludedDirs").value = (cfg.excluded_dir_names || []).join(", ");
    $("#cfgFinalKws").value = (cfg.final_keywords || []).join(", ");
    $("#cfgAnnotatedKws").value = (cfg.annotated_keywords || []).join(", ");
    $("#cfgNoiseTokens").value = (cfg.draft_noise_tokens || []).join(", ");
    if ($("#cfgSearchSynonyms")) {
      $("#cfgSearchSynonyms").value = (cfg.search_synonyms || []).join("\n");
    }
    setDirty(false);
  }

  function renderTierList(tier) {
    const container = $(`#list-${tier}`);
    const list = state.config?.tiers?.[tier] || [];
    if (list.length === 0) {
      container.innerHTML = `<div class="tier-desc">暂未配置目录</div>`;
      return;
    }
    container.innerHTML = list.map((p, idx) => {
      const exists = state.pathStatus[p];
      const badge = exists === true
        ? `<span class="status-cell status-ok">有效</span>`
        : exists === false
          ? `<span class="status-cell status-miss">未找到</span>`
          : "";
      return `
        <div class="path-row">
          <div class="path-row-left">
            ${badge}
            <span class="path-text">${esc(p)}</span>
          </div>
          <button class="btn-link btn-danger-link" data-remove-tier="${tier}" data-idx="${idx}">移除</button>
        </div>
      `;
    }).join("");
  }

  function renderExcludedPathsList() {
    const container = $("#list-excluded-paths");
    const list = state.config?.excluded_paths || [];
    if (list.length === 0) {
      container.innerHTML = `<div class="tier-desc">暂未配置例外排除目录</div>`;
      return;
    }
    container.innerHTML = list.map((p, idx) => {
      const exists = state.pathStatus[p];
      const badge = exists === true
        ? `<span class="status-cell status-ok">有效</span>`
        : exists === false
          ? `<span class="status-cell status-miss">未找到</span>`
          : "";
      return `
        <div class="path-row">
          <div class="path-row-left">
            ${badge}
            <span class="path-text">${esc(p)}</span>
          </div>
          <button class="btn-link btn-danger-link" data-remove-excluded-path="${idx}">移除</button>
        </div>
      `;
    }).join("");
  }

  function renderAiAgentsList() {
    const container = $("#list-ai-agents");
    if (!container) return;
    const list = state.config?.ai_agent_dirs || [];
    if (list.length === 0) {
      container.innerHTML = `<div class="tier-desc">暂未配置 AI 助手目录</div>`;
      return;
    }
    container.innerHTML = list.map((ent, idx) => {
      const p = ent.path || "";
      const name = ent.name || "AI助手";
      const exists = state.pathStatus[p];
      const badge = exists === true
        ? `<span class="status-cell status-ok">有效</span>`
        : exists === false
          ? `<span class="status-cell status-miss">未找到</span>`
          : "";
      return `
        <div class="path-row">
          <div class="path-row-left">
            <span class="status-cell status-note">${esc(name)}</span>
            ${badge}
            <span class="path-text">${esc(p)}</span>
          </div>
          <button class="btn-link btn-danger-link" data-remove-agent="${idx}">移除</button>
        </div>
      `;
    }).join("");
  }

  function renderExtGrid() {
    const allowed = new Set((state.config?.allowed_extensions || []).map((e) => e.toLowerCase()));
    const allExts = Array.from(new Set([...PRESET_EXTS, ...allowed]));
    $("#extPresetGrid").innerHTML = allExts.map((ext) => `
      <label class="ext-option">
        <input type="checkbox" class="ext-cb" value="${esc(ext)}" ${allowed.has(ext) ? "checked" : ""}>
        <span>${esc(ext)}</span>
      </label>
    `).join("");
  }

  function parseTokenInput(text) {
    return String(text || "")
      .split(/[,，\n\r]+/)
      .map((s) => s.trim())
      .filter(Boolean);
  }

  function collectConfigFromUI() {
    const exts = $$(".ext-cb:checked").map((cb) => cb.value);
    return {
      enable_version_archive: $("#cfgEnableVersion").checked,
      enable_authority_dedup: $("#cfgEnableDedup").checked,
      keep_latest_docx_and_pdf_together: $("#cfgKeepDocxPdf").checked,
      tiers: {
        T1_core: [...(state.config.tiers.T1_core || [])],
        T2_sync: [...(state.config.tiers.T2_sync || [])],
        T3_cache: [...(state.config.tiers.T3_cache || [])]
      },
      quarantine_root: $("#cfgQuarantineRoot").value.trim(),
      archive_folder_name: $("#cfgArchiveFolder").value.trim(),
      annotated_subfolder_name: $("#cfgAnnotatedFolder").value.trim(),
      obsidian: {
        enabled: true,
        vault_path: $("#cfgObsidianVault").value.trim(),
        assets_subfolder: $("#cfgObsidianSubfolder").value.trim() || "03_Assets_Index",
        agent_subfolder: $("#cfgObsidianAgentSubfolder").value.trim() || "04_AI_Agent_Memory",
        schedule_interval_min: Number($("#cfgObsidianSchedule").value) || 0,
        include_excerpts: $("#cfgObsidianExcerpts").checked,
        excerpt_max_chars: 220,
        auto_link_agents: $("#cfgObsidianAutoLink").checked,
        auto_sync_after_apply: $("#cfgObsidianAutoSync").checked,
        max_files_per_card: Number($("#cfgObsidianMaxFiles").value) || 80
      },
      langextract: {
        model_id: $("#cfgLxModelId").value.trim() || "gemini-2.5-flash",
        model_url: $("#cfgLxModelUrl").value.trim(),
        api_key: $("#cfgLxApiKey").value.trim(),
        max_input_chars: 12000
      },
      chat_archive: {
        enabled: true,
        archive_dir: ($("#cfgChatArchiveDir")?.value || "").trim(),
        schedule_interval_min: Number($("#cfgChatArchiveSchedule")?.value ?? 60),
        enable_antigravity: $("#cfgChatEnAntigravity") ? $("#cfgChatEnAntigravity").checked : true,
        enable_workbuddy: $("#cfgChatEnWorkbuddy") ? $("#cfgChatEnWorkbuddy").checked : true,
        enable_kimi: $("#cfgChatEnKimi") ? $("#cfgChatEnKimi").checked : true,
        enable_codex: $("#cfgChatEnCodex") ? $("#cfgChatEnCodex").checked : true,
        skip_background_automations: $("#cfgChatSkipBg") ? $("#cfgChatSkipBg").checked : true,
        auto_link_projects: $("#cfgChatAutoLink") ? $("#cfgChatAutoLink").checked : true,
        max_chars_per_turn: 12000
      },
      search_synonyms: String($("#cfgSearchSynonyms")?.value || "")
        .split(/\r?\n/)
        .map((s) => s.trim())
        .filter(Boolean),
      ai_agent_dirs: [...(state.config.ai_agent_dirs || [])],
      allowed_extensions: exts,
      excluded_paths: [...(state.config.excluded_paths || [])],
      excluded_dir_names: parseTokenInput($("#cfgExcludedDirs").value),
      final_keywords: parseTokenInput($("#cfgFinalKws").value),
      annotated_keywords: parseTokenInput($("#cfgAnnotatedKws").value),
      draft_noise_tokens: parseTokenInput($("#cfgNoiseTokens").value)
    };
  }

  async function saveConfig(silent = false) {
    const payload = collectConfigFromUI();
    const res = await api("/api/config", "POST", payload);
    state.config = res.config;
    state.pathStatus = res.path_status || {};
    renderConfig();
    if (!silent) showToast("配置已保存至 docguard_config.json", "success");
  }

  // History
  async function loadHistory() {
    try {
      const res = await api("/api/history");
      state.history = res.history || [];
      renderHistory();
    } catch (err) {
      showToast(`读取操作台账失败：${err.message}`, "error");
    }
  }

  function renderHistory() {
    const container = $("#historyList");
    if (!state.history || state.history.length === 0) {
      container.innerHTML = `<div class="panel empty-cell">暂无操作台账记录。执行安全移动后，此处将自动记录并支持一键还原。</div>`;
      return;
    }
    container.innerHTML = state.history.map((h, idx) => {
      const canUndo = h.restorable_count > 0;
      const rows = (h.records || []).slice(0, 100).map((r) => `
        <tr>
          <td class="col-type">${
            r.engine === "version_archive"
              ? "版本冷归档"
              : r.engine === "t1_internal_dedup"
                ? "T1 内部去重"
                : r.engine === "t3_adopt"
                  ? "T3 孤本收编"
                  : "权重去重"
          }</td>
          <td class="col-src">${esc(r.source)}</td>
          <td class="col-dst">${esc(r.target)}</td>
          <td class="col-size">${formatSize(r.size)}</td>
        </tr>
      `).join("");

      return `
        <div class="history-card">
          <div class="history-head">
            <div class="history-meta">
              <div class="history-title">执行时间：${esc(h.created_at)}</div>
              <div class="history-sub">共移动 ${h.count} 份文档 · 总大小 ${formatSize(h.total_size)} · 当前可还原 ${h.restorable_count} 份</div>
            </div>
            <div class="action-group">
              <button class="btn btn-sm" data-toggle-history="${idx}">展开明细</button>
              <button class="btn btn-sm btn-primary" data-undo-manifest="${esc(h.manifest_name)}" data-undo-count="${h.restorable_count}" ${canUndo ? "" : "disabled"}>
                ${canUndo ? "一键还原此次操作" : "已还原或文件已变更"}
              </button>
            </div>
          </div>
          <div class="history-details" id="history-detail-${idx}" hidden>
            <div class="table-wrap">
              <table class="data-table">
                <thead>
                  <tr>
                    <th class="col-type">类型</th>
                    <th>原路径</th>
                    <th>移动后路径</th>
                    <th class="col-size">大小</th>
                  </tr>
                </thead>
                <tbody>${rows}</tbody>
              </table>
            </div>
          </div>
        </div>
      `;
    }).join("");
  }

  async function loadChatArchiveStatus() {
    const el = $("#chatArchiveStatusLine");
    if (!el) return;
    try {
      const res = await api("/api/chat-archive/status");
      const st = res.status || {};
      state.chatArchiveRoot = st.archive_root || "";
      const parts = Object.entries(st.by_folder || {})
        .filter(([, c]) => c > 0)
        .map(([k, c]) => `${k} ${c} 篇`);
      el.textContent = `当前存档目录：${st.archive_root || "未设置"} · 已归档 ${st.total_archived || 0} 篇${parts.length ? `（${parts.join(" · ")}）` : ""}${st.last_run ? ` · 最近归档 ${st.last_run}` : ""}`;
    } catch (_) {
      el.textContent = "对话归档状态暂未就绪";
    }
  }

  async function syncChatArchives(triggerBtn = null) {
    const btnCfg = $("#btnSyncChatArchive");
    const btnSearch = $("#btnSyncChatFromSearch");
    const btns = [btnCfg, btnSearch].filter(Boolean);
    const oldTexts = btns.map((b) => b.textContent);
    btns.forEach((b) => {
      b.disabled = true;
      b.textContent = "正在归档 AI 对话...";
    });
    try {
      const payload = state.configDirty ? { config: collectConfigFromUI(), force: false } : { force: false };
      const res = await api("/api/chat-archive/sync", "POST", payload);
      if (state.configDirty) setDirty(false);
      const a = res.archive || {};
      const byTool = Object.entries(a.by_tool || {})
        .map(([k, v]) => `${k} ${v.total_valid} 篇`)
        .join(" / ");
      showToast(
        `AI 对话归档完成：新增或更新 ${a.written || 0} 篇，未变化跳过 ${a.skipped_unchanged || 0} 篇${byTool ? `（${byTool}）` : ""}`,
        "success"
      );
      await loadChatArchiveStatus();
    } catch (err) {
      showToast(`AI 对话归档失败：${err.message}`, "error");
    } finally {
      btns.forEach((b, i) => {
        b.disabled = false;
        b.textContent = oldTexts[i];
      });
    }
  }

  async function syncObsidianAssets() {
    if (state.busy) return;
    const btnTop = $("#btnSyncObsidian");
    const btnCfg = $("#btnSyncObsidianFromConfig");
    const origTop = btnTop.textContent;
    btnTop.disabled = true;
    btnTop.textContent = "正在同步 Obsidian...";
    if (btnCfg) btnCfg.disabled = true;

    try {
      const body = {};
      if (state.configDirty) {
        body.config = collectConfigFromUI();
      }
      const res = await api("/api/obsidian/sync", "POST", body);
      if (body.config) {
        const cfgRes = await api("/api/config");
        state.config = cfgRes.config;
        state.pathStatus = cfgRes.path_status || {};
        renderConfig();
      }
      const s = res.sync;
      const aiNote = s.agent_total_cards > 0
        ? `；AI记忆卡 ${s.agent_total_cards} 张（新${s.agent_created_cards}/更${s.agent_updated_cards}/跳${s.agent_skipped_cards}），自动语义双链 ${s.agent_links_created} 条`
        : "";
      showToast(
        `Obsidian 同步完成：正式资产卡 ${s.total_cards} 张（新${s.created_cards}/更${s.updated_cards}/跳${s.skipped_cards}）${aiNote}`,
        "success"
      );
    } catch (err) {
      showToast(`同步 Obsidian 失败：${err.message}`, "error");
    } finally {
      btnTop.disabled = false;
      btnTop.textContent = origTop;
      if (btnCfg) btnCfg.disabled = false;
    }
  }

  // Run Scan
  async function runScan(saveFirst = false) {
    if (state.busy) return;
    state.busy = true;
    const scanBtn = $("#btnRunScan");
    const origText = scanBtn.textContent;
    scanBtn.textContent = "正在只读体检...";
    scanBtn.disabled = true;
    $("#btnSaveAndScan").disabled = true;
    $("#btnOpenApplyModal").disabled = true;

    try {
      const body = {};
      if (saveFirst || state.configDirty) {
        body.config = collectConfigFromUI();
      }
      const res = await api("/api/scan", "POST", body);
      if (body.config) {
        const cfgRes = await api("/api/config");
        state.config = cfgRes.config;
        state.pathStatus = cfgRes.path_status || {};
        renderConfig();
      }
      applyPlanToState(res.plan);
      switchTab("scan");
      switchSubview("items");
      showToast(`体检完成：共扫描 ${res.plan.stats.total_scanned} 份文档，发现 ${res.plan.items.length} 条可优化项`, "success");
    } catch (err) {
      showToast(`体检失败：${err.message}`, "error");
    } finally {
      state.busy = false;
      scanBtn.textContent = origText;
      scanBtn.disabled = false;
      $("#btnSaveAndScan").disabled = false;
      updateCheckedStats();
    }
  }

  // Apply modal & execution
  function openApplyModal() {
    const items = (state.plan?.items || []).filter((i) => state.checkedIds.has(i.id));
    if (items.length === 0) return;
    state.applyModalMode = "standard";
    const verCnt = items.filter((i) => i.engine === "version_archive").length;
    const dedupCnt = items.filter((i) => i.engine === "authority_dedup").length;
    const totalBytes = items.reduce((acc, i) => acc + Number(i.size || 0), 0);

    $("#applyModalTitle").textContent = "确认执行安全移动";
    $("#applyModalSummary").innerHTML = `
      <div>项目内版本冷归档：<strong>${verCnt}</strong> 份</div>
      <div>跨目录权重去重隔离：<strong>${dedupCnt}</strong> 份</div>
      <div>合计待移动文档：<strong>${items.length}</strong> 份（约 ${formatSize(totalBytes)}）</div>
      <div>物理删除数量：<strong>0</strong> 份</div>
    `;
    $("#applyModal").hidden = false;
  }

  function openT1ApplyModal() {
    const { sources, totalBytes } = collectPendingT1Quarantine();
    if (sources.length === 0) return;
    state.applyModalMode = "t1";
    const modeLabel = state.t1Mode === "folders" ? "T1 重复目录对冗余清理" : "T1 异名/零散重复副本清理";
    $("#applyModalTitle").textContent = "确认将 T1 重复副本移入安全隔离区";
    $("#applyModalSummary").innerHTML = `
      <div>治理模式：<strong>${modeLabel}</strong></div>
      <div>待移入隔离区文档：<strong>${sources.length}</strong> 份（约 ${formatSize(totalBytes)}）</div>
      <div>安全保护锁：<strong>每组内容至少保留 1 份主本在 T1 原位</strong></div>
      <div>物理删除数量：<strong>0</strong> 份（生成 CSV 台账与一键还原脚本）</div>
    `;
    $("#applyModal").hidden = false;
  }

  function openT3AdoptModal() {
    const items = [];
    let totalBytes = 0;
    const orphanMap = new Map((state.plan?.t3_orphans || []).map((o) => [o.path, o]));
    for (const p of state.t3SelectedPaths) {
      const targetDir = state.t3TargetDirMap.get(p);
      if (targetDir && orphanMap.has(p)) {
        items.push({ source: p, target_dir: targetDir });
        totalBytes += Number(orphanMap.get(p).size || 0);
      }
    }
    if (items.length === 0) return;
    state.applyModalMode = "t3_adopt";
    $("#applyModalTitle").textContent = "确认收编 T3 孤本至 T1 正式目录";
    $("#applyModalSummary").innerHTML = `
      <div>待收编孤本数量：<strong>${items.length}</strong> 份（约 ${formatSize(totalBytes)}）</div>
      <div>重名保护：<strong>若目标目录已有同名文件，自动附加 _dup 后缀，绝不覆盖</strong></div>
      <div>物理删除数量：<strong>0</strong> 份（生成 CSV 台账与一键还原脚本）</div>
    `;
    $("#applyModal").hidden = false;
  }

  function openCleanEmptyModal() {
    const count = state.emptySelectedPaths.size;
    if (count === 0) return;
    state.applyModalMode = "empty_clean";
    $("#applyModalTitle").textContent = "确认清理纯空文件夹";
    $("#applyModalSummary").innerHTML = `
      <div>待清理纯空文件夹：<strong>${count}</strong> 个</div>
      <div>安全机制：<strong>仅调用系统 rmdir 删除 0 文件纯空目录，若目录内有任何文件会自动拒绝删除</strong></div>
      <div>审计记录：<strong>自动保存清理记录至 logs\\empty_dirs_cleaned_*.json</strong></div>
    `;
    $("#applyModal").hidden = false;
  }

  async function confirmApply() {
    const btn = $("#btnConfirmApply");
    btn.disabled = true;
    btn.textContent = "正在执行...";

    try {
      if (state.applyModalMode === "empty_clean") {
        const dirs = Array.from(state.emptySelectedPaths);
        const res = await api("/api/empty-dirs/clean", "POST", { dirs });
        $("#applyModal").hidden = true;
        state.emptyDirs = res.empty_dirs || [];
        state.emptySelectedPaths = new Set();
        renderEmptyDirsTable();
        const r = res.result;
        const failMsg = r.failed && r.failed.length > 0 ? `，跳过/失败 ${r.failed.length} 个（可能非空或被占用）` : "";
        showToast(`空目录清理完成：成功删除 ${r.removed_count} 个纯空文件夹${failMsg}`, "success");
        return;
      }

      let res;
      if (state.applyModalMode === "t3_adopt") {
        const items = [];
        for (const p of state.t3SelectedPaths) {
          const td = state.t3TargetDirMap.get(p);
          if (td) items.push({ source: p, target_dir: td });
        }
        if (items.length === 0) return;
        res = await api("/api/adopt-t3", "POST", { items });
      } else if (state.applyModalMode === "t1") {
        const { sources, reasonMap } = collectPendingT1Quarantine();
        if (sources.length === 0) return;
        res = await api("/api/apply-t1", "POST", { sources, reason_map: reasonMap });
      } else {
        const ids = Array.from(state.checkedIds);
        if (ids.length === 0) return;
        res = await api("/api/apply", "POST", { item_ids: ids });
      }
      $("#applyModal").hidden = true;
      state.history = res.history || [];
      renderHistory();
      applyPlanToState(res.plan);
      const r = res.result;
      const protNote = r.protected_skips ? `（安全锁自动保留 ${r.protected_skips} 组主本）` : "";
      if (r.failed && r.failed.length > 0) {
        const firstErr = r.failed[0];
        const errDetail = `${firstErr.source} -> ${firstErr.error}`;
        showToast(
          `移动完成：成功 ${r.moved_count} 份，失败 ${r.failed.length} 份。首个原因：${errDetail}`,
          r.moved_count > 0 ? "info" : "error"
        );
      } else {
        showToast(`移动完成：成功 ${r.moved_count} 份，跳过 ${r.skipped_count} 份${protNote}。已生成一键还原台账。`, "success");
      }
    } catch (err) {
      showToast(`执行失败：${err.message}`, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "确认安全移动";
    }
  }

  // Undo modal & execution
  function openUndoModal(manifestName, count) {
    state.pendingUndoManifest = manifestName;
    $("#undoModalDesc").textContent = `即将将台账 ${manifestName} 中的 ${count} 份文档恢复回原路径。如果原路径已有同名新文件，程序将自动跳过保护，绝不覆盖。`;
    $("#undoModal").hidden = false;
  }

  async function confirmUndo() {
    if (!state.pendingUndoManifest) return;
    const btn = $("#btnConfirmUndo");
    btn.disabled = true;
    btn.textContent = "正在还原...";
    try {
      const res = await api("/api/undo", "POST", { manifest_name: state.pendingUndoManifest });
      $("#undoModal").hidden = true;
      state.history = res.history || [];
      renderHistory();
      const r = res.result;
      showToast(`还原完成：成功恢复 ${r.restored} 份，跳过 ${r.skipped} 份。`, "success");
    } catch (err) {
      showToast(`还原失败：${err.message}`, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "立即还原至原位";
      state.pendingUndoManifest = null;
    }
  }

  // Events
  function bindEvents() {
    $$(".nav-tab").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    $$(".seg-btn[data-subview]").forEach((btn) => {
      btn.addEventListener("click", () => switchSubview(btn.dataset.subview));
    });

    $$(".t1-mode-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchT1Mode(btn.dataset.t1Mode));
    });

    $("#btnApplyT1").addEventListener("click", openT1ApplyModal);

    ["#filterFolderKw", "#filterFolderSubset", "#filterFolderPageSize"].forEach((sel) => {
      $(sel).addEventListener("input", () => { state.t1PairsPage = 1; renderFolderPairs(); });
      $(sel).addEventListener("change", () => { state.t1PairsPage = 1; renderFolderPairs(); });
    });

    ["#filterT1FileKw", "#filterT1FileKind", "#filterT1FileSort", "#filterT1FilePageSize"].forEach((sel) => {
      $(sel).addEventListener("input", () => { state.t1GroupsPage = 1; renderT1FileGroups(); });
      $(sel).addEventListener("change", () => { state.t1GroupsPage = 1; renderT1FileGroups(); });
    });

    $("#btnCheckFilteredPairs").addEventListener("click", () => {
      const filtered = getFilteredFolderPairs();
      const pageSize = getT1PairsPageSize(filtered.length);
      const start = (state.t1PairsPage - 1) * pageSize;
      filtered.slice(start, start + pageSize).forEach((p) => state.t1SelectedPairs.add(p.pair_id));
      renderFolderPairs();
      updateT1ActionButton();
    });

    $("#btnCheckAllFilteredPairs").addEventListener("click", () => {
      getFilteredFolderPairs().forEach((p) => state.t1SelectedPairs.add(p.pair_id));
      renderFolderPairs();
      updateT1ActionButton();
    });

    $("#btnUncheckAllPairs").addEventListener("click", () => {
      state.t1SelectedPairs.clear();
      renderFolderPairs();
      updateT1ActionButton();
    });

    $("#btnCheckPageT1Groups").addEventListener("click", () => {
      const filtered = getFilteredT1FileGroups();
      const pageSize = getT1GroupsPageSize(filtered.length);
      const start = (state.t1GroupsPage - 1) * pageSize;
      filtered.slice(start, start + pageSize).forEach((g) => state.t1SelectedGroups.add(g.group_id));
      renderT1FileGroups();
      updateT1ActionButton();
    });

    $("#btnCheckAllFilteredT1Groups").addEventListener("click", () => {
      getFilteredT1FileGroups().forEach((g) => state.t1SelectedGroups.add(g.group_id));
      renderT1FileGroups();
      updateT1ActionButton();
    });

    $("#btnUncheckAllT1Groups").addEventListener("click", () => {
      state.t1SelectedGroups.clear();
      renderT1FileGroups();
      updateT1ActionButton();
    });

    $("#btnGoConfigFromBanner").addEventListener("click", () => switchTab("config"));
    $("#btnRunScan").addEventListener("click", () => runScan(false));
    $("#btnSyncObsidian").addEventListener("click", syncObsidianAssets);
    $("#btnSyncObsidianFromConfig").addEventListener("click", syncObsidianAssets);
    $("#btnSyncChatArchive")?.addEventListener("click", (e) => syncChatArchives(e.currentTarget));
    $("#btnSyncChatFromSearch")?.addEventListener("click", (e) => syncChatArchives(e.currentTarget));
    $("#btnOpenChatArchiveDir")?.addEventListener("click", async () => {
      if (!state.chatArchiveRoot) return;
      try {
        await api("/api/open-path", "POST", { path: state.chatArchiveRoot });
      } catch (err) {
        showToast(err.message, "error");
      }
    });
    $("#btnPickChatArchiveDir")?.addEventListener("click", async () => {
      try {
        const res = await api("/api/pick-folder", "POST", { initial_dir: $("#cfgChatArchiveDir").value.trim() });
        if (res.path) {
          $("#cfgChatArchiveDir").value = res.path;
          setDirty(true);
        }
      } catch (err) {
        showToast(err.message, "error");
      }
    });
    $("#btnPickObsidianVault").addEventListener("click", async () => {
      try {
        const res = await api("/api/pick-folder", "POST", { initial_dir: $("#cfgObsidianVault").value.trim() });
        if (res.path) {
          $("#cfgObsidianVault").value = res.path;
          setDirty(true);
        }
      } catch (err) {
        showToast(err.message, "error");
      }
    });
    $("#btnSaveConfig").addEventListener("click", () => saveConfig(false).catch((e) => showToast(e.message, "error")));
    $("#btnSaveAndScan").addEventListener("click", () => runScan(true));
    $("#btnRefreshHistory").addEventListener("click", loadHistory);

    // Filter controls
    ["#filterKeyword", "#filterEngine", "#filterExt", "#filterChecked", "#filterSort"].forEach((sel) => {
      $(sel).addEventListener("input", renderItemsTable);
      $(sel).addEventListener("change", renderItemsTable);
    });
    ["#filterOrphanKeyword", "#filterOrphanMatch", "#filterOrphanPageSize"].forEach((sel) => {
      $(sel).addEventListener("input", () => { state.t3Page = 1; renderOrphansTable(state.plan?.t3_orphans || []); });
      $(sel).addEventListener("change", () => { state.t3Page = 1; renderOrphansTable(state.plan?.t3_orphans || []); });
    });

    $("#btnRecommendT3").addEventListener("click", runT3Recommend);
    $("#btnAdoptT3").addEventListener("click", openT3AdoptModal);
    $("#masterOrphanCb").addEventListener("change", (e) => {
      const filtered = getFilteredOrphans();
      const pageSize = getOrphanPageSize(filtered.length);
      const start = (state.t3Page - 1) * pageSize;
      filtered.slice(start, start + pageSize).forEach((o) => {
        if (!state.t3TargetDirMap.get(o.path)) return;
        if (e.target.checked) state.t3SelectedPaths.add(o.path);
        else state.t3SelectedPaths.delete(o.path);
      });
      renderOrphansTable(state.plan?.t3_orphans || []);
    });
    $("#btnCheckPageOrphans").addEventListener("click", () => {
      const filtered = getFilteredOrphans();
      const pageSize = getOrphanPageSize(filtered.length);
      const start = (state.t3Page - 1) * pageSize;
      filtered.slice(start, start + pageSize).forEach((o) => {
        if (state.t3TargetDirMap.get(o.path)) state.t3SelectedPaths.add(o.path);
      });
      renderOrphansTable(state.plan?.t3_orphans || []);
    });
    $("#btnCheckAllMatchedOrphans").addEventListener("click", () => {
      getFilteredOrphans().forEach((o) => {
        if (state.t3TargetDirMap.get(o.path)) state.t3SelectedPaths.add(o.path);
      });
      renderOrphansTable(state.plan?.t3_orphans || []);
    });
    $("#btnUncheckAllOrphans").addEventListener("click", () => {
      state.t3SelectedPaths.clear();
      renderOrphansTable(state.plan?.t3_orphans || []);
    });

    // Semantic search events
    $("#btnStartFullIndex").addEventListener("click", () => startSearchIndex(false, false));
    $("#btnStartBm25Index").addEventListener("click", () => startSearchIndex(true, false));
    $("#btnBackfillLegacy").addEventListener("click", () => startSearchIndex(false, true));
    $("#btnStopIndex").addEventListener("click", stopSearchIndex);
    $("#btnDoSearch").addEventListener("click", runSemanticSearch);
    $("#searchQueryInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter") runSemanticSearch();
    });
    $("#searchModeSel").addEventListener("change", () => {
      if (($("#searchQueryInput").value || "").trim()) runSemanticSearch();
    });
    $("#searchExtSel").addEventListener("change", () => {
      if (($("#searchQueryInput").value || "").trim()) runSemanticSearch();
    });
    $("#searchSourceSel").addEventListener("change", () => {
      if (($("#searchQueryInput").value || "").trim()) runSemanticSearch();
    });
    $("#searchRerankCb").addEventListener("change", () => {
      const sel = $("#searchMinRerankSel");
      if (sel) sel.hidden = !$("#searchRerankCb").checked;
      if (($("#searchQueryInput").value || "").trim()) runSemanticSearch();
    });
    $("#searchMinRerankSel").addEventListener("change", () => {
      if (($("#searchQueryInput").value || "").trim()) runSemanticSearch();
    });

    $("#btnPickAgentDir").addEventListener("click", async () => {
      try {
        const res = await api("/api/pick-folder", "POST", {});
        if (res.path) {
          if (!Array.isArray(state.config.ai_agent_dirs)) state.config.ai_agent_dirs = [];
          const customName = ($("#input-agent-name").value || "").trim() || res.path.split(/[\\/]/).pop() || "AI助手";
          if (!state.config.ai_agent_dirs.some((a) => a.path.toLowerCase() === res.path.toLowerCase())) {
            state.config.ai_agent_dirs.push({ name: customName, path: res.path });
            state.pathStatus[res.path] = true;
            $("#input-agent-name").value = "";
            renderAiAgentsList();
            setDirty(true);
          }
        }
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    $("#btnAddAgentDir").addEventListener("click", () => {
      const nameIn = $("#input-agent-name");
      const pathIn = $("#input-agent-path");
      const p = pathIn.value.trim();
      if (!p) return;
      const name = nameIn.value.trim() || p.split(/[\\/]/).pop() || "AI助手";
      if (!Array.isArray(state.config.ai_agent_dirs)) state.config.ai_agent_dirs = [];
      if (!state.config.ai_agent_dirs.some((a) => a.path.toLowerCase() === p.toLowerCase())) {
        state.config.ai_agent_dirs.push({ name, path: p });
        renderAiAgentsList();
        setDirty(true);
      }
      nameIn.value = "";
      pathIn.value = "";
    });

    // Empty dirs events
    $("#btnScanEmptyDirs").addEventListener("click", scanEmptyDirs);
    $("#btnCleanEmptyDirs").addEventListener("click", openCleanEmptyModal);
    ["#filterEmptyKw", "#filterEmptyTier"].forEach((sel) => {
      $(sel).addEventListener("input", renderEmptyDirsTable);
      $(sel).addEventListener("change", renderEmptyDirsTable);
    });
    $("#masterEmptyCb").addEventListener("change", (e) => {
      getFilteredEmptyDirs().forEach((d) => {
        if (e.target.checked) state.emptySelectedPaths.add(d.path);
        else state.emptySelectedPaths.delete(d.path);
      });
      renderEmptyDirsTable();
    });
    $("#btnCheckAllEmpty").addEventListener("click", () => {
      getFilteredEmptyDirs().forEach((d) => state.emptySelectedPaths.add(d.path));
      renderEmptyDirsTable();
    });
    $("#btnUncheckAllEmpty").addEventListener("click", () => {
      state.emptySelectedPaths.clear();
      renderEmptyDirsTable();
    });

    // Master checkbox
    $("#masterCheckbox").addEventListener("change", (e) => {
      const filtered = getFilteredItems();
      if (e.target.checked) {
        filtered.forEach((it) => state.checkedIds.add(it.id));
      } else {
        filtered.forEach((it) => state.checkedIds.delete(it.id));
      }
      renderItemsTable();
      updateCheckedStats();
    });

    // Bulk selection buttons
    $("#btnCheckFiltered").addEventListener("click", () => {
      getFilteredItems().forEach((it) => state.checkedIds.add(it.id));
      renderItemsTable();
      updateCheckedStats();
    });
    $("#btnUncheckFiltered").addEventListener("click", () => {
      getFilteredItems().forEach((it) => state.checkedIds.delete(it.id));
      renderItemsTable();
      updateCheckedStats();
    });
    $("#btnResetDefault").addEventListener("click", () => {
      state.checkedIds = new Set(
        (state.plan?.items || []).filter((i) => i.default_checked).map((i) => i.id)
      );
      renderItemsTable();
      updateCheckedStats();
    });

    // Apply & Undo modals
    $("#btnOpenApplyModal").addEventListener("click", openApplyModal);
    $("#btnCancelApply").addEventListener("click", () => { $("#applyModal").hidden = true; });
    $("#btnConfirmApply").addEventListener("click", confirmApply);

    $("#btnCancelUndo").addEventListener("click", () => { $("#undoModal").hidden = true; });
    $("#btnConfirmUndo").addEventListener("click", confirmUndo);
    $("#btnCloseExtract").addEventListener("click", () => { $("#extractModal").hidden = true; });
    $("#btnSaveExtractObsidian").addEventListener("click", async () => {
      if (!state.lastExtractResult) return;
      const btn = $("#btnSaveExtractObsidian");
      btn.disabled = true;
      btn.textContent = "正在写入 Obsidian...";
      try {
        const res = await api("/api/extract/save-obsidian", "POST", { extract: state.lastExtractResult });
        $("#extractModal").hidden = true;
        showToast(`已生成 Obsidian 纪要卡片：${res.saved.title}.md`, "success");
      } catch (err) {
        showToast(`写入失败：${err.message}`, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "写入 Obsidian 会议纪要";
      }
    });

    // Config dirty tracking
    $("#tab-config").addEventListener("input", () => setDirty(true));
    $("#tab-config").addEventListener("change", () => setDirty(true));

    // Add custom extension
    $("#btnAddCustomExt").addEventListener("click", () => {
      let val = $("#inputCustomExt").value.trim().toLowerCase();
      if (!val) return;
      if (!val.startsWith(".")) val = "." + val;
      const current = new Set((state.config.allowed_extensions || []).map((e) => e.toLowerCase()));
      $$(".ext-cb:checked").forEach((cb) => current.add(cb.value.toLowerCase()));
      current.add(val);
      state.config.allowed_extensions = Array.from(current);
      $("#inputCustomExt").value = "";
      renderExtGrid();
      setDirty(true);
    });

    // Pick / add excluded path
    $("#btnPickExcludedPath").addEventListener("click", async () => {
      try {
        const res = await api("/api/pick-folder", "POST", {});
        if (res.path) {
          if (!Array.isArray(state.config.excluded_paths)) state.config.excluded_paths = [];
          if (!state.config.excluded_paths.includes(res.path)) {
            state.config.excluded_paths.push(res.path);
            state.pathStatus[res.path] = true;
            renderExcludedPathsList();
            setDirty(true);
          }
        }
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    $("#btnAddExcludedPath").addEventListener("click", () => {
      const input = $("#input-excluded-path");
      const val = input.value.trim();
      if (!val) return;
      if (!Array.isArray(state.config.excluded_paths)) state.config.excluded_paths = [];
      if (!state.config.excluded_paths.includes(val)) {
        state.config.excluded_paths.push(val);
        renderExcludedPathsList();
        setDirty(true);
      }
      input.value = "";
    });

    // Pick quarantine folder
    $("#btnPickQuarantine").addEventListener("click", async () => {
      try {
        const res = await api("/api/pick-folder", "POST", { initial_dir: $("#cfgQuarantineRoot").value.trim() });
        if (res.path) {
          $("#cfgQuarantineRoot").value = res.path;
          setDirty(true);
        }
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.body.addEventListener("change", (e) => {
      const orphanSel = e.target.closest("[data-orphan-select]");
      if (orphanSel) {
        const p = orphanSel.dataset.orphanSelect;
        const val = orphanSel.value;
        if (val) {
          state.t3TargetDirMap.set(p, val);
          state.t3SelectedPaths.add(p);
        } else {
          state.t3TargetDirMap.delete(p);
          state.t3SelectedPaths.delete(p);
        }
        renderOrphansTable(state.plan?.t3_orphans || []);
      }
    });

    // Delegated clicks across document
    document.body.addEventListener("click", async (e) => {
      const rowCb = e.target.closest(".row-cb");
      if (rowCb) {
        const id = Number(rowCb.dataset.id);
        if (rowCb.checked) state.checkedIds.add(id);
        else state.checkedIds.delete(id);
        renderItemsTable();
        updateCheckedStats();
        return;
      }

      const pairCb = e.target.closest(".pair-cb");
      if (pairCb) {
        const pid = Number(pairCb.dataset.pairId);
        if (pairCb.checked) state.t1SelectedPairs.add(pid);
        else state.t1SelectedPairs.delete(pid);
        renderFolderPairs();
        updateT1ActionButton();
        return;
      }

      const pairRadio = e.target.closest(".pair-keep-radio");
      if (pairRadio) {
        const pid = Number(pairRadio.dataset.pairId);
        state.t1PairKeepSide.set(pid, pairRadio.value);
        renderFolderPairs();
        updateT1ActionButton();
        return;
      }

      const toggleSamples = e.target.closest("[data-toggle-pair-samples]");
      if (toggleSamples) {
        const pid = toggleSamples.dataset.togglePairSamples;
        const box = $(`#pair-samples-${pid}`);
        box.hidden = !box.hidden;
        toggleSamples.textContent = box.hidden ? "查看重复文件明细" : "收起明细";
        return;
      }

      const pairsPageBtn = e.target.closest("[data-pairs-page]");
      if (pairsPageBtn && !pairsPageBtn.disabled) {
        state.t1PairsPage = Number(pairsPageBtn.dataset.pairsPage);
        renderFolderPairs();
        return;
      }

      const t1GroupCb = e.target.closest(".t1-group-cb");
      if (t1GroupCb) {
        const gid = Number(t1GroupCb.dataset.groupId);
        if (t1GroupCb.checked) state.t1SelectedGroups.add(gid);
        else state.t1SelectedGroups.delete(gid);
        renderT1FileGroups();
        updateT1ActionButton();
        return;
      }

      const t1GroupRadio = e.target.closest(".t1-group-keep-radio");
      if (t1GroupRadio) {
        const gid = Number(t1GroupRadio.dataset.groupId);
        state.t1GroupKeepIdx.set(gid, Number(t1GroupRadio.value));
        renderT1FileGroups();
        updateT1ActionButton();
        return;
      }

      const groupsPageBtn = e.target.closest("[data-groups-page]");
      if (groupsPageBtn && !groupsPageBtn.disabled) {
        state.t1GroupsPage = Number(groupsPageBtn.dataset.groupsPage);
        renderT1FileGroups();
        return;
      }

      const orphanCb = e.target.closest(".orphan-cb");
      if (orphanCb) {
        const p = orphanCb.dataset.orphanPath;
        if (orphanCb.checked) state.t3SelectedPaths.add(p);
        else state.t3SelectedPaths.delete(p);
        renderOrphansTable(state.plan?.t3_orphans || []);
        return;
      }

      const pickOrphanDir = e.target.closest("[data-pick-orphan-dir]");
      if (pickOrphanDir) {
        const p = pickOrphanDir.dataset.pickOrphanDir;
        try {
          const cur = state.t3TargetDirMap.get(p) || (state.config?.tiers?.T1_core?.[0] || "");
          const res = await api("/api/pick-folder", "POST", { initial_dir: cur });
          if (res.path) {
            state.t3TargetDirMap.set(p, res.path);
            state.t3SelectedPaths.add(p);
            renderOrphansTable(state.plan?.t3_orphans || []);
          }
        } catch (err) {
          showToast(err.message, "error");
        }
        return;
      }

      const orphansPageBtn = e.target.closest("[data-orphans-page]");
      if (orphansPageBtn && !orphansPageBtn.disabled) {
        state.t3Page = Number(orphansPageBtn.dataset.orphansPage);
        renderOrphansTable(state.plan?.t3_orphans || []);
        return;
      }

      const emptyCb = e.target.closest(".empty-cb");
      if (emptyCb) {
        const p = emptyCb.dataset.emptyPath;
        if (emptyCb.checked) state.emptySelectedPaths.add(p);
        else state.emptySelectedPaths.delete(p);
        renderEmptyDirsTable();
        return;
      }

      const extractBtn = e.target.closest("[data-extract-file]");
      if (extractBtn) {
        const targetPath = extractBtn.dataset.extractFile;
        extractBtn.disabled = true;
        const oldText = extractBtn.textContent;
        extractBtn.textContent = "抽取中...";
        try {
          const res = await api("/api/extract", "POST", { path: targetPath });
          const ex = res.extract;
          state.lastExtractResult = ex;
          $("#extractModalTitle").textContent = `要点抽取：${ex.filename}`;
          $("#extractModalNotice").textContent = ex.notice || "";
          const list = ex.extractions || [];
          if (list.length === 0) {
            $("#extractModalBody").innerHTML = `<div>未抽取到明显的结构化要点。</div>`;
          } else {
            $("#extractModalBody").innerHTML = list.map((item) => {
              const attrKeys = Object.keys(item.attributes || {});
              const attrStr = attrKeys.length
                ? ` <span class="pair-meta-text">(${attrKeys.map((k) => `${k}: ${item.attributes[k]}`).join(" · ")})</span>`
                : "";
              return `<div><span class="status-cell status-ver">${esc(item.category)}</span> ${esc(item.text)}${attrStr}</div>`;
            }).join("");
          }
          $("#extractModal").hidden = false;
        } catch (err) {
          showToast(`抽取失败：${err.message}`, "error");
        } finally {
          extractBtn.disabled = false;
          extractBtn.textContent = oldText;
        }
        return;
      }

      const toggleSnippetBtn = e.target.closest("[data-toggle-snippet]");
      if (toggleSnippetBtn) {
        const el = document.getElementById(toggleSnippetBtn.dataset.toggleSnippet);
        if (el) {
          el.classList.toggle("expanded");
          toggleSnippetBtn.textContent = el.classList.contains("expanded") ? "收起片段" : "展开更多片段";
        }
        return;
      }

      const openFileBtn = e.target.closest("[data-open-file]");
      if (openFileBtn) {
        try {
          await api("/api/open-file", "POST", { path: openFileBtn.dataset.openFile });
        } catch (err) {
          showToast(err.message, "error");
        }
        return;
      }

      const openBtn = e.target.closest("[data-open-path]");
      if (openBtn) {
        try {
          await api("/api/open-path", "POST", { path: openBtn.dataset.openPath });
        } catch (err) {
          showToast(err.message, "error");
        }
        return;
      }

      const addTierBtn = e.target.closest("[data-add-tier]");
      if (addTierBtn) {
        const tier = addTierBtn.dataset.addTier;
        const input = $(`#input-${tier}`);
        const val = input.value.trim();
        if (!val) return;
        if (!state.config.tiers[tier].includes(val)) {
          state.config.tiers[tier].push(val);
          renderTierList(tier);
          setDirty(true);
        }
        input.value = "";
        return;
      }

      const pickTierBtn = e.target.closest("[data-pick-tier]");
      if (pickTierBtn) {
        const tier = pickTierBtn.dataset.pickTier;
        try {
          const res = await api("/api/pick-folder", "POST", {});
          if (res.path && !state.config.tiers[tier].includes(res.path)) {
            state.config.tiers[tier].push(res.path);
            state.pathStatus[res.path] = true;
            renderTierList(tier);
            setDirty(true);
          }
        } catch (err) {
          showToast(err.message, "error");
        }
        return;
      }

      const remTierBtn = e.target.closest("[data-remove-tier]");
      if (remTierBtn) {
        const tier = remTierBtn.dataset.removeTier;
        const idx = Number(remTierBtn.dataset.idx);
        state.config.tiers[tier].splice(idx, 1);
        renderTierList(tier);
        setDirty(true);
        return;
      }

      const remExBtn = e.target.closest("[data-remove-excluded-path]");
      if (remExBtn) {
        const idx = Number(remExBtn.dataset.removeExcludedPath);
        state.config.excluded_paths.splice(idx, 1);
        renderExcludedPathsList();
        setDirty(true);
        return;
      }

      const remAgentBtn = e.target.closest("[data-remove-agent]");
      if (remAgentBtn) {
        const idx = Number(remAgentBtn.dataset.removeAgent);
        state.config.ai_agent_dirs.splice(idx, 1);
        renderAiAgentsList();
        setDirty(true);
        return;
      }

      const toggleHist = e.target.closest("[data-toggle-history]");
      if (toggleHist) {
        const idx = toggleHist.dataset.toggleHistory;
        const detail = $(`#history-detail-${idx}`);
        detail.hidden = !detail.hidden;
        toggleHist.textContent = detail.hidden ? "展开明细" : "收起明细";
        return;
      }

      const undoBtn = e.target.closest("[data-undo-manifest]");
      if (undoBtn) {
        openUndoModal(undoBtn.dataset.undoManifest, undoBtn.dataset.undoCount);
      }
    });
  }

  init();
})();
