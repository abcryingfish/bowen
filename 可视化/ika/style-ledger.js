(function () {
  "use strict";

  const ledgerPath = "/api/style-monitor";
  const modelLegs = [["high", "高分组"], ["low", "低分组"]];
  const relativeRange = "60d";
  const cacheDuration = 120_000;
  const esc = value => String(value ?? "").replace(/[&<>"']/g, c => (
    {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]
  ));

  function resolveApiBase() {
    const query = new URLSearchParams(location.search);
    const candidates = [window.STYLE_MONITOR_API_BASE, query.get("api_base"), query.get("api")];
    try {
      candidates.push(localStorage.getItem("RESULTS_API_BASE"), localStorage.getItem("API_BASE_URL"));
    } catch {}
    for (const value of candidates) {
      const raw = String(value || "").trim();
      if (!raw) continue;
      try {
        const url = new URL(/^https?:\/\//i.test(raw) ? raw : "http://" + raw);
        return url.origin;
      } catch {}
    }
    if (location.protocol === "https:") return location.origin;
    return "http://" + (location.hostname || "127.0.0.1") + ":8000";
  }

  const apiBase = resolveApiBase();
  const sourcePage = location.protocol === "file:"
    ? "http://127.0.0.1:8086/模型有效性/index.html"
    : "../模型有效性/index.html";

  async function readLedger(path, signal) {
    const response = await fetch(apiBase + ledgerPath + path, {cache:"no-store", signal});
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error?.message || "风格账本接口请求失败");
    return payload;
  }

  async function positions(model, leg, signal) {
    const params = new URLSearchParams({model_id:model.model_id, leg});
    const data = await readLedger("/positions?" + params, signal);
    if (data.model_id !== model.model_id || data.leg !== leg || !Array.isArray(data.items) || data.message) {
      throw new Error(data.message || "账本持仓信息不完整");
    }
    return data;
  }

  async function latestRelative(model, signal) {
    const params = new URLSearchParams({model_id:model.model_id, range:relativeRange, benchmark_code:"000001.SH"});
    const data = await readLedger("/curves?" + params, signal);
    const points = data.series?.relative;
    if (data.model_id !== model.model_id || data.range !== relativeRange || !Array.isArray(points)) {
      throw new Error("相对曲线数据无效");
    }
    const latest = points.filter(point => point && point.time && Number.isFinite(point.value)).at(-1);
    if (latest?.time > model.latest_date) throw new Error("模型账本已更新");
    return latest;
  }

  async function loadSnapshot() {
    const signal = AbortSignal.timeout(18_000);
    const summary = await readLedger("/summary", signal);
    if (!Array.isArray(summary.models) || !summary.models.length) throw new Error("模型范围暂时无法读取");

    const snapshot = {
      modelCount:summary.models.length, completed:0,
      missing:[], failed:[], relativeFailed:[], byCode:new Map()
    };
    // 账本请求串行执行，同页的个股共用这次读取。
    for (const model of summary.models) {
      if (!model.latest_date) {
        snapshot.missing.push(model.title);
        continue;
      }

      let complete = true;
      const codes = new Set();
      for (const [leg, label] of modelLegs) {
        const groupTitle = model.title + " · " + label;
        try {
          const latest = await positions(model, leg, signal);
          const members = latest.items.filter(item => item.effective_weight > 0);
          const expected = model["holding_count_" + leg];
          if (members.length !== expected || (members.length && !latest.date) || latest.date > model.latest_date) {
            complete = false;
            snapshot.failed.push(groupTitle);
          }

          for (const item of members) {
            const code = /^([0-9]{6})(?:\.(?:SH|SZ|BJ))?$/i.exec(item.htsc_code)?.[1];
            if (code) codes.add(code);
          }
        } catch {
          complete = false;
          snapshot.failed.push(groupTitle);
        }
      }
      if (complete) snapshot.completed++;
      if (!codes.size) continue;
      const entry = {title:model.title, relative:null};
      try {
        entry.relative = await latestRelative(model, signal);
      } catch {
        snapshot.relativeFailed.push(model.title);
      }
      for (const code of codes) {
        if (!snapshot.byCode.has(code)) snapshot.byCode.set(code, []);
        snapshot.byCode.get(code).push(entry);
      }
    }
    return snapshot;
  }

  let pending, expiresAt = 0;
  function getSnapshot(refresh) {
    if (pending && (!expiresAt || (!refresh && Date.now() < expiresAt))) return pending;
    expiresAt = 0;
    pending = loadSnapshot().finally(() => {expiresAt = Date.now() + cacheDuration;});
    return pending;
  }

  function valueMarkup(relative) {
    if (!relative) return '<span class="muted">暂无</span>';
    return '<span title="' + esc(relative.value) + '">' + relative.value.toFixed(2) + '</span>';
  }

  function resultMarkup(result, code, detailed) {
    const entries = result.byCode.get(code) || [];
    const coverage = result.completed < result.modelCount
      ? ' · 已核对 ' + result.completed + '/' + result.modelCount + ' 个' : "";
    const count = '<p class="style-ledger-status hint">命中 ' + entries.length
      + ' 个风格 · ' + relativeRange.toUpperCase() + ' 相对曲线（起点 100）' + coverage + '</p>';
    const problems = [
      result.missing.length ? "暂无持仓账本 · " + result.missing.join("、") : "",
      result.failed.length ? "持仓待核对 · " + result.failed.join("、") : "",
      result.relativeFailed.length ? "相对值读取失败 · " + result.relativeFailed.join("、") : ""
    ].filter(Boolean);
    const notices = problems.map(message => '<p class="hint style-ledger-warning">' + esc(message) + '</p>').join("");
    const retry = result.failed.length || result.relativeFailed.length
      ? '<button type="button" class="plain style-ledger-retry">重新读取</button>' : "";
    const link = '<a class="style-ledger-source" href="' + esc(sourcePage)
      + '" target="_blank" rel="noopener">查看模型有效性 ↗</a>';
    if (!entries.length) {
      const empty = result.completed === result.modelCount
        ? "该股当前未进入这些风格的高分组或低分组。" : "已读取的账本中暂无该股持仓。";
      return count + '<p class="style-ledger-empty hint">' + empty + '</p>' + notices + retry + (detailed ? link : "");
    }

    if (!detailed) {
      const rows = entries.map(entry => '<li><div class="split"><strong>' + esc(entry.title)
        + '</strong><span class="style-ledger-value">' + valueMarkup(entry.relative) + '</span></div>'
        + (entry.relative ? '<small class="hint">' + esc(entry.relative.time) + '</small>' : "") + '</li>').join("");
      return count + '<ul class="style-ledger-list">' + rows + '</ul>' + notices + retry;
    }

    const rows = entries.map(entry => '<tr><th scope="row">' + esc(entry.title) + '</th>'
      + '<td class="style-ledger-value">' + valueMarkup(entry.relative) + '</td>'
      + '<td class="style-ledger-date">' + esc(entry.relative?.time || "—") + '</td></tr>').join("");
    return count + '<div class="style-ledger-scroll"><table class="calc-table style-ledger-table"><thead><tr>'
      + '<th scope="col">风格</th><th scope="col">最新相对值</th><th scope="col">日期</th>'
      + '</tr></thead><tbody>' + rows + '</tbody></table></div>' + notices + retry + link;
  }

  async function draw(mount, refresh = false) {
    mount.innerHTML = '<p class="hint" role="status">正在查询风格组合账本…</p>';
    try {
      const snapshot = await getSnapshot(refresh);
      if (!mount.isConnected) return;
      mount.innerHTML = resultMarkup(snapshot, mount.dataset.styleStock, mount.dataset.styleView === "detail");
    } catch {
      if (!mount.isConnected) return;
      mount.innerHTML = '<p class="hint style-ledger-warning" role="status">风格账本暂时无法读取。</p>'
        + '<button type="button" class="plain style-ledger-retry">重新读取</button>';
    }
    mount.querySelector(".style-ledger-retry")?.addEventListener("click", () => draw(mount, true));
  }

  window.ikaStyleLedger = {
    mount(root) {
      const mount = root.querySelector("[data-style-stock]");
      if (mount) draw(mount);
    }
  };
})();
