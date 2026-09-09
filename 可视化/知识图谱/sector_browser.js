(() => {
  "use strict";

  /* 同花顺板块浏览 v2 — 视觉重构版
     数据源：/api/market/sector-list 与 /api/market/sector-constituents */

  const els = {
    panel:            document.getElementById("sector-browser-panel"),
    open:             document.getElementById("sector-browse-button"),
    close:            document.getElementById("sector-browser-close"),
    tabs:             Array.from(document.querySelectorAll("#sector-browser-panel .sector-browser-tabs [role=tab]")),
    list:             document.getElementById("sector-browser-list"),
    search:           document.getElementById("sector-browser-search-input"),
    clear:            document.getElementById("sector-browser-clear"),
    status:           document.getElementById("sector-browser-status"),
    detail:           document.getElementById("sector-browser-detail"),
    snapshot:         document.getElementById("sector-browser-snapshot"),
    stats:            document.getElementById("sector-browser-stats"),
    listCount:        document.getElementById("sector-browser-list-count"),
    detailCount:      document.getElementById("sector-browser-detail-count"),
  };

  const PREFIX_LABELS = { "": "全部", 881: "一级行业", 882: "二级行业", 885: "概念", 886: "地域" };
  const LEVEL_MAP = { 881: "一级行业", 882: "二级行业", 885: "概念板块", 886: "地域板块" };

  const state = {
    sectors: [],
    prefix: "",
    keyword: "",
    selectedCode: "",
    requestId: 0,
    snapshotDate: "",
  };

  /* ── helpers ── */
  function apiBase() {
    const requestedPort = new URLSearchParams(location.search).get("api_port");
    const protocol = location.protocol === "https:" ? "https:" : "http:";
    if (requestedPort && /^\d{2,5}$/.test(requestedPort)) return `${protocol}//${location.hostname || "127.0.0.1"}:${requestedPort}`;
    if (location.port === "8000") return location.origin;
    return `${protocol}//${location.hostname || "127.0.0.1"}:8000`;
  }

  async function fetchJson(url, { timeoutMs = 20000 } = {}) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const response = await fetch(url, { signal: controller.signal, headers: { Accept: "application/json" } });
      if (!response.ok) {
        let detail = "";
        try { const body = await response.json(); detail = body?.error?.message || body?.error?.detail || ""; } catch (_) { }
        throw new Error(`HTTP ${response.status}${detail ? " " + detail : ""}`);
      }
      return await response.json();
    } finally {
      clearTimeout(timer);
    }
  }

  function setStatus(text, isError = false) {
    els.status.textContent = text;
    els.status.style.color = isError ? "var(--danger)" : "";
  }

  function sectorLevel(code) {
    const key = code.slice(0, 3);
    return LEVEL_MAP[key] || "同花顺板块";
  }

  function visibleSectors() {
    const prefix = state.prefix;
    const keyword = state.keyword.trim().toLowerCase();
    return state.sectors.filter((item) => {
      if (prefix && !item.code.startsWith(prefix)) return false;
      if (!keyword) return true;
      return item.code.toLowerCase().includes(keyword)
        || (item.name || "").toLowerCase().includes(keyword)
        || (item.level || "").toLowerCase().includes(keyword);
    });
  }

  /* ── render ── */
  function renderTabs() {
    const counts = {};
    for (const item of state.sectors) {
      const key = item.code.slice(0, 3);
      counts[""] = (counts[""] || 0) + 1;
      if (key in counts) counts[key] += 1;
    }
    for (const button of els.tabs) {
      const prefix = button.dataset.prefix || "";
      const badge = button.querySelector(".sector-tab-count");
      if (badge) badge.textContent = counts[prefix] ? `(${counts[prefix]})` : "";
    }
  }

  function updateListCount() {
    const visible = visibleSectors();
    const total = state.sectors.length;
    if (els.listCount) {
      els.listCount.textContent = visible.length === total
        ? `${total} 个`
        : `${visible.length} / ${total} 个`;
    }
  }

  function renderList() {
    const items = visibleSectors();
    els.list.textContent = "";
    updateListCount();

    if (!items.length) {
      const li = document.createElement("li");
      li.textContent = "没有匹配的板块";
      li.style.cursor = "default";
      li.style.color = "var(--muted)";
      li.style.padding = "20px 12px";
      li.style.textAlign = "center";
      els.list.appendChild(li);
      return;
    }

    const fragment = document.createDocumentFragment();
    for (const item of items) {
      const li = document.createElement("li");
      li.dataset.code = item.code;
      li.setAttribute("role", "option");
      li.setAttribute("aria-selected", String(item.code === state.selectedCode));
      if (item.code === state.selectedCode) li.classList.add("is-selected");

      /* main row: name + level badge */
      const main = document.createElement("div");
      main.className = "sector-item-main";
      const name = document.createElement("span");
      name.className = "sector-item-name";
      name.textContent = item.name || "(未命名)";
      const level = document.createElement("span");
      level.className = "sector-item-level";
      level.textContent = sectorLevel(item.code);
      main.append(name, level);

      /* sub row: code + count */
      const sub = document.createElement("div");
      sub.className = "sector-item-sub";
      const code = document.createElement("span");
      code.className = "sector-item-code";
      code.textContent = item.code;
      const count = document.createElement("span");
      count.className = "sector-item-count";
      count.textContent = `${item.constituent_count} 只`;
      sub.append(code, count);

      li.append(main, sub);
      li.addEventListener("click", () => selectSector(item.code));
      fragment.appendChild(li);
    }
    els.list.appendChild(fragment);
  }

  /* ── sparkline ── */
  function sparklineSvg(values, { width = 48, height = 22 } = {}) {
    const nums = (values || []).map(Number).filter(Number.isFinite);
    if (nums.length < 2) return null;
    const min = Math.min(...nums);
    const max = Math.max(...nums);
    const range = max - min || 1;
    const pad = 2;
    const pts = nums.map((v, i) => {
      const x = pad + (i / (nums.length - 1)) * (width - pad * 2);
      const y = pad + (1 - (v - min) / range) * (height - pad * 2);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });
    const last = nums[nums.length - 1];
    const first = nums[0];
    const rising = last >= first;
    const stroke = rising ? "#d4422b" : "#16804f";
    return `<svg class="constituent-sparkline" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" aria-hidden="true"><polyline fill="none" stroke="${stroke}" stroke-width="1.3" points="${pts.join(" ")}"/></svg>`;
  }

  function returnOf(row) {
    const closes = (Array.isArray(row.closes_20d) ? row.closes_20d : []).map(Number).filter(Number.isFinite);
    if (closes.length < 2 || closes[0] === 0) return null;
    return (closes[closes.length - 1] / closes[0] - 1) * 100;
  }

  /* ── select sector ── */
  async function selectSector(code) {
    const item = state.sectors.find((entry) => entry.code === code);
    if (!item) return;
    state.selectedCode = code;
    document.querySelectorAll("#sector-browser-list li").forEach((li) => {
      li.classList.toggle("is-selected", li.dataset.code === code);
    });

    const requestId = ++state.requestId;
    els.detail.innerHTML = "";
    setStatus(`正在读取 ${item.code}（${item.name}）成分股…`);

    /* Hero area */
    const hero = document.createElement("div");
    hero.className = "sector-detail-hero";
    const titleRow = document.createElement("div");
    titleRow.className = "sector-detail-title";
    const h3 = document.createElement("h3");
    h3.textContent = item.name;
    const codeSpan = document.createElement("span");
    codeSpan.className = "sector-detail-code";
    codeSpan.textContent = item.code;
    titleRow.append(h3, codeSpan);
    const chips = document.createElement("div");
    chips.className = "sector-detail-chips";
    const levelChip = document.createElement("span");
    levelChip.className = "chip chip-accent";
    levelChip.textContent = sectorLevel(item.code);
    const snapshotChip = document.createElement("span");
    snapshotChip.className = "chip";
    snapshotChip.textContent = `快照 ${state.snapshotDate || "?"}`;
    const countChip = document.createElement("span");
    countChip.className = "chip";
    countChip.textContent = `${item.constituent_count} 只成分`;
    chips.append(levelChip, snapshotChip, countChip);
    hero.append(titleRow, chips);
    els.detail.appendChild(hero);

    /* Loading indicator */
    const loading = document.createElement("div");
    loading.className = "sector-detail-loading";
    loading.textContent = "加载成分股数据…";
    els.detail.appendChild(loading);

    try {
      const params = new URLSearchParams({ sector_code: code });
      const payload = await fetchJson(`${apiBase()}/api/market/sector-constituents?${params.toString()}`);
      if (requestId !== state.requestId) return;
      const rows = Array.isArray(payload.items) ? payload.items : [];
      setStatus(`${item.code} · 快照 ${payload.meta?.snapshot_date || "?"} · ${rows.length} 只成分股`);
      if (els.detailCount) els.detailCount.textContent = `${rows.length} 只`;

      /* Remove loading */
      loading.remove();

      if (!rows.length) {
        const empty = document.createElement("div");
        empty.className = "sector-browser-detail-empty";
        empty.style.minHeight = "120px";
        empty.innerHTML = `<p>该板块暂无可用成分股</p>`;
        els.detail.appendChild(empty);
        return;
      }

      const sorted = rows.slice().sort((left, right) => {
        const lr = returnOf(left);
        const rr = returnOf(right);
        const lOk = Number.isFinite(lr);
        const rOk = Number.isFinite(rr);
        if (lOk !== rOk) return lOk ? -1 : 1;
        if (!lOk) return String(left.code).localeCompare(String(right.code));
        return rr - lr || String(left.code).localeCompare(String(right.code));
      });

      /* Table header */
      const tableWrap = document.createElement("div");
      tableWrap.className = "sector-table-wrap";
      const thead = document.createElement("div");
      thead.className = "sector-table-head";
      thead.innerHTML = "<span>代码</span><span>名称</span><span style='text-align:right'>区间涨跌</span><span style='text-align:center'>走势</span>";
      tableWrap.appendChild(thead);

      /* Rows */
      const fragment = document.createDocumentFragment();
      for (const row of sorted) {
        const line = document.createElement("div");
        line.className = "sector-constituent-row";

        const codeEl = document.createElement("span");
        codeEl.className = "constituent-code";
        codeEl.textContent = row.code || "--";

        const nameEl = document.createElement("span");
        nameEl.className = "constituent-name";
        nameEl.textContent = row.name || "未命名股票";

        const retEl = document.createElement("span");
        retEl.className = "constituent-return";
        const rate = returnOf(row);
        retEl.textContent = Number.isFinite(rate) ? `${rate >= 0 ? "+" : ""}${rate.toFixed(2)}%` : "--";
        if (Number.isFinite(rate)) retEl.classList.add(rate >= 0 ? "positive" : "negative");

        line.append(codeEl, nameEl, retEl);
        const svg = sparklineSvg(row.closes_20d);
        if (svg) line.insertAdjacentHTML("beforeend", svg);
        fragment.appendChild(line);
      }
      tableWrap.appendChild(fragment);
      els.detail.appendChild(tableWrap);
    } catch (error) {
      if (requestId !== state.requestId) return;
      loading.remove();
      setStatus(`成分股读取失败：${error.message}`, true);
      const errDiv = document.createElement("div");
      errDiv.className = "sector-browser-detail-empty";
      errDiv.style.minHeight = "120px";
      errDiv.innerHTML = `<p><span style="color:var(--danger)">⚠</span> ${error.message}</p>`;
      els.detail.appendChild(errDiv);
    }
  }

  /* ── load catalog ── */
  async function loadCatalog() {
    state.selectedCode = "";
    els.detail.innerHTML = "";
    const empty = document.createElement("div");
    empty.className = "sector-browser-detail-empty";
    empty.innerHTML = `<svg viewBox="0 0 48 48" width="44" height="44" aria-hidden="true"><rect x="6" y="8" width="36" height="32" rx="4" fill="none" stroke="currentColor" stroke-width="2.4"/><path d="M6 16h36M14 12v8" stroke="currentColor" stroke-width="2.4"/><path d="M15 28l6-5 5 4 7-8" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>
      <p>从左侧选择一个板块，查看它的最新成分股</p>`;
    els.detail.appendChild(empty);
    if (els.detailCount) els.detailCount.textContent = "";

    setStatus("正在读取同花顺板块目录…");
    els.list.textContent = "";
    try {
      const payload = await fetchJson(`${apiBase()}/api/market/sector-list`);
      state.sectors = Array.isArray(payload.items) ? payload.items : [];
      state.snapshotDate = payload.meta?.snapshot_date || "";

      /* Update header meta */
      if (els.snapshot) els.snapshot.textContent = state.snapshotDate || "—";
      if (els.stats) {
        const sc = state.sectors.length;
        els.stats.textContent = `${sc} 个板块${state.snapshotDate ? " · 快照 " + state.snapshotDate : ""}`;
      }

      renderTabs();
      renderList();
      setStatus(`本地成分快照 ${state.snapshotDate || "?"} · 共 ${state.sectors.length} 个板块`);
      if (state.sectors.length && state.selectedCode) selectSector(state.selectedCode);
    } catch (error) {
      setStatus(`板块目录读取失败：${error.message}`, true);
    }
  }

  /* ── panel open / close ── */
  function openPanel() {
    els.panel.hidden = false;
    els.search.focus();
    if (!state.sectors.length) loadCatalog();
  }

  function closePanel() {
    els.panel.hidden = true;
  }

  /* ── bind ── */
  function bind() {
    els.open?.addEventListener("click", openPanel);
    els.close?.addEventListener("click", closePanel);
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !els.panel.hidden) {
        els.panel.hidden = true;
      }
    });

    for (const button of els.tabs) {
      button.addEventListener("click", () => {
        for (const other of els.tabs) other.classList.toggle("is-active", other === button);
        button.classList.add("is-active");
        state.prefix = button.dataset.prefix || "";
        renderList();
      });
    }

    els.search.addEventListener("input", () => {
      state.keyword = els.search.value;
      if (els.clear) els.clear.hidden = !els.search.value;
      renderList();
    });

    els.clear?.addEventListener("click", () => {
      els.search.value = "";
      els.clear.hidden = true;
      state.keyword = "";
      renderList();
      els.search.focus();
    });
  }

  bind();
})();