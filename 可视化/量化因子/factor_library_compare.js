/* 量化因子页专用：只读比较两份已落盘因子，不改变主看板/回测的数据来源。 */
(() => {
    "use strict";
    const opener = document.getElementById("factor-compare-open");
    if (!opener) return;
    const dialog = document.createElement("dialog");
    dialog.id = "factor-compare-dialog";
    dialog.className = "factor-compare-dialog";
    dialog.setAttribute("aria-labelledby", "fc-title");
    dialog.innerHTML = `
        <header class="fc-header"><div><h2 id="fc-title">新旧因子对比</h2>
          <p>同一股票 · 同一因子 · 同一日期范围 <span class="fc-readonly">只读比较</span></p></div>
          <button id="fc-close" type="button" aria-label="关闭新旧对比">✕</button></header>
        <form id="fc-form" class="fc-controls">
          <label>股票代码<input id="fc-code" required autocomplete="off" placeholder="300702.SZ"></label>
          <label class="fc-factor-label">搜索因子<input id="fc-search" type="search" placeholder="名称或英文标识" autocomplete="off">
            <select id="fc-factor" aria-label="对比因子" required></select></label>
          <label>开始日期<input id="fc-from" type="date" min="2010-01-01" required></label>
          <label>结束日期<input id="fc-to" type="date" required></label>
          <button id="fc-run" type="submit" class="fc-primary">开始对比</button>
        </form>
        <div id="fc-versions" class="fc-versions">主看板继续使用新版；这里仅比较已保存日频，不混入今天的实时快照。</div>
        <div id="fc-status" role="status" aria-live="polite" class="fc-status">正在加载因子目录…</div>
        <div class="fc-viewbar"><div class="fc-modes" role="group" aria-label="曲线版本">
          <button type="button" data-mode="overlay" aria-pressed="true">叠加对比</button>
          <button type="button" data-mode="new" aria-pressed="false">只看新版</button>
          <button type="button" data-mode="old" aria-pressed="false">只看旧版</button></div>
          <span class="fc-legend"><i class="fc-new"></i>新版 <i class="fc-old"></i>旧版（虚线）</span>
          <button id="fc-fit" type="button">显示全区间</button></div>
        <div id="fc-chart" class="fc-chart" aria-label="新旧因子曲线"></div>
        <div id="fc-hover" class="fc-hover">移动到曲线上查看同一天的新旧值；缺失状态见明细表。</div>
        <div id="fc-summary" class="fc-summary"></div>
        <div class="fc-tablebar"><label>记录筛选 <select id="fc-filter">
          <option value="differences">只看差异与缺失变化</option><option value="all">全部记录</option>
          <option value="changed">仅数值差异</option><option value="missing">缺失／记录问题</option>
          <option value="new_date">仅新版新增日期</option></select></label>
          <span>点击日期定位曲线；新版新增日期单列，不计入共同日期差异。</span></div>
        <div class="fc-tablewrap"><table><thead><tr><th>日期</th><th>旧版</th><th>新版</th><th>新版 − 旧版</th><th>比较结果</th></tr></thead>
          <tbody id="fc-rows"></tbody></table></div>
        <div class="fc-pagination"><span id="fc-page-label"></span><button id="fc-prev" type="button">上一页</button><button id="fc-next" type="button">下一页</button></div>
        <footer class="fc-footer">“缺失”与0不同；“无记录”表示该库没有对应股票／日期。
          连续值容差：1e−7 + 1e−6 × max(|旧值|, |新值|)。差异不自动代表某一版错误。</footer>`;
    document.body.appendChild(dialog);
    const el = (id) => document.getElementById(id);
    const apiBase = typeof API_BASE_URL !== "undefined" ? API_BASE_URL : `${location.protocol}//${location.hostname}:8000`;
    let catalog = [], catalogPromise, labels = {}, data = null, plot, oldSeries, newSeries;
    let request = null, serial = 0, openSerial = 0, page = 0, mode = "overlay", byDate = new Map();
    const PAGE_SIZE = 100;
    const statuses = {same: "一致", within_tolerance: "容差内微差", changed: "数值不同",
        missing_changed: "缺失／有效值变化", both_missing: "双方缺失", old_only: "仅旧版有记录",
        new_only: "仅新版有记录", new_date: "新版新增日期"};
    const states = {missing: "缺失", absent: "无记录", invalid: "无效数值"};
    const format = (value) => Number.isFinite(value) ? Number(value).toLocaleString("zh-CN", {maximumSignificantDigits: 10}) : "—";
    const valueText = (row, side) => row[`${side}_state`] === "valid" ? format(row[`${side}_value`]) : states[row[`${side}_state`]];
    const dateText = (time) => typeof time === "string" ? time : typeof time === "number"
        ? new Date(time * 1000).toISOString().slice(0, 10)
        : time ? `${time.year}-${String(time.month).padStart(2, "0")}-${String(time.day).padStart(2, "0")}` : "";

    async function json(url, signal) {
        const response = await fetch(apiBase + url, {signal});
        const body = await response.json();
        if (response.status === 404 && url.startsWith("/api/market/factor-compare") &&
            body.error?.code !== "DATA_NOT_FOUND") {
            throw new Error("对比接口尚未加载，请重启看图 API（start_api_server.bat）后重试。");
        }
        if (!response.ok) throw new Error(body.error?.message || `请求失败（${response.status}）`);
        return body;
    }
    function fillFactors(preferred) {
        const selected = preferred || el("fc-factor").value;
        const keyword = el("fc-search").value.trim().toLowerCase();
        el("fc-factor").replaceChildren();
        for (const id of catalog) {
            const title = `${labels[id] || id} · ${id}`;
            if (keyword && !title.toLowerCase().includes(keyword)) continue;
            el("fc-factor").add(new Option(title, id));
        }
        if ([...el("fc-factor").options].some((x) => x.value === selected)) el("fc-factor").value = selected;
    }
    function loadCatalog() {
        if (!catalogPromise) catalogPromise = Promise.all([
            json("/api/market/factor-compare/catalog"), json("/api/market/factors?interval=1day")
        ]).then(([allowed, existing]) => {
            catalog = allowed.factors;
            labels = { ...existing.factor_labels, hong_bottom_fishing_score: "H抄底总分", "洪抄底总分": "H抄底总分" };
        }).catch((error) => { catalogPromise = null; throw error; });
        return catalogPromise;
    }
    function clearResults(message) {
        request?.abort(); serial += 1; data = null; page = 0; byDate.clear();
        oldSeries?.setData([]); newSeries?.setData([]);
        el("fc-summary").replaceChildren(); el("fc-rows").replaceChildren();
        el("fc-versions").textContent = "主看板继续使用新版；这里仅比较已保存日频，不混入今天的实时快照。";
        el("fc-page-label").textContent = "";
        el("fc-prev").disabled = el("fc-next").disabled = true;
        el("fc-status").textContent = message;
        el("fc-status").classList.remove("fc-error");
        el("fc-hover").textContent = "缺失不补0；仅显示两份库实际保存的日频记录。";
        el("fc-run").disabled = false;
    }
    function ensurePlot() {
        if (plot) return;
        const container = el("fc-chart");
        plot = LightweightCharts.createChart(container, {
            width: container.clientWidth, height: container.clientHeight,
            layout: {background: {color: "#111b2c"}, textColor: "#b4c2d8"},
            grid: {vertLines: {color: "#202e44"}, horzLines: {color: "#202e44"}},
            rightPriceScale: {borderColor: "#334155"}, timeScale: {borderColor: "#334155", timeVisible: false},
            localization: {locale: "zh-CN"}, crosshair: {mode: 0},
        });
        newSeries = plot.addSeries(LightweightCharts.LineSeries, {color: "#38bdf8", lineWidth: 3, title: "新版", priceLineVisible: false, priceFormat: {type: "custom", formatter: format}});
        oldSeries = plot.addSeries(LightweightCharts.LineSeries, {color: "#fbbf24", lineWidth: 2, lineStyle: 2, title: "旧版", priceLineVisible: false, priceFormat: {type: "custom", formatter: format}});
        plot.subscribeCrosshairMove((param) => {
            const row = byDate.get(dateText(param.time));
            if (row) el("fc-hover").textContent = `${row.date}　旧版 ${valueText(row, "old")}　新版 ${valueText(row, "new")}　差值 ${format(row.delta)}　${statuses[row.status]}`;
        });
        new ResizeObserver(() => {
            if (dialog.open && container.clientWidth) plot.resize(container.clientWidth, container.clientHeight);
        }).observe(container);
        applyMode();
    }
    function applyMode() {
        oldSeries?.applyOptions({visible: mode !== "new"});
        newSeries?.applyOptions({visible: mode !== "old"});
        dialog.querySelectorAll("[data-mode]").forEach((button) => button.setAttribute("aria-pressed", String(button.dataset.mode === mode)));
    }
    function selectedRows() {
        if (!data) return [];
        const kind = el("fc-filter").value;
        return data.rows.filter((r) => {
            if (kind === "all") return true;
            if (kind === "differences") return ["changed", "missing_changed", "new_only", "old_only"].includes(r.status);
            if (kind === "missing") return ["missing_changed", "new_only", "old_only", "both_missing"].includes(r.status);
            return r.status === kind;
        }).slice().reverse();
    }
    function renderTable() {
        const rows = selectedRows(), pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
        page = Math.min(page, pages - 1);
        const body = el("fc-rows"); body.replaceChildren();
        for (const row of rows.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE)) {
            const tr = document.createElement("tr"); tr.dataset.status = row.status;
            const td = document.createElement("td"), button = document.createElement("button");
            button.type = "button"; button.className = "fc-date-link"; button.textContent = row.date;
            button.addEventListener("click", () => {
                const i = data.rows.findIndex((x) => x.date === row.date);
                const lo = data.rows[Math.max(0, i - 15)].date, hi = data.rows[Math.min(data.rows.length - 1, i + 15)].date;
                if (lo !== hi) plot.timeScale().setVisibleRange({from: lo, to: hi});
                el("fc-hover").textContent = `${row.date}　旧版 ${valueText(row, "old")}　新版 ${valueText(row, "new")}　${statuses[row.status]}`;
            });
            td.appendChild(button); tr.appendChild(td);
            for (const text of [valueText(row, "old"), valueText(row, "new"), format(row.delta), statuses[row.status]]) {
                const cell = document.createElement("td"); cell.textContent = text; tr.appendChild(cell);
            }
            body.appendChild(tr);
        }
        if (!rows.length) {
            const row = body.insertRow(), cell = row.insertCell(); cell.colSpan = 5;
            cell.className = "fc-empty";
            cell.textContent = data?.rows.length ? "当前筛选下没有记录。可切换“全部记录”或“仅新版新增日期”。" : "该股票、因子和区间没有已保存的日频记录。";
        }
        el("fc-page-label").textContent = `${rows.length}条记录 · 第${page + 1}/${pages}页`;
        el("fc-prev").disabled = page === 0; el("fc-next").disabled = page >= pages - 1;
    }
    function renderResult() {
        ensurePlot(); byDate = new Map(data.rows.map((r) => [r.date, r]));
        for (const [side, series] of [["new", newSeries], ["old", oldSeries]]) {
            series.setData(data.rows.map((r) => r[`${side}_state`] === "valid"
                ? {time: r.date, value: r[`${side}_value`]} : {time: r.date}));
        }
        plot.timeScale().fitContent(); applyMode();
        const m = data.meta, s = data.summary;
        el("fc-versions").textContent = `新版正式库截至 ${m.new_latest_date || "无数据"}　|　旧版备份截至 ${m.old_latest_date || "无此因子"}　|　日频已落盘对比，不影响主图用库`;
        const summary = el("fc-summary"); summary.replaceChildren();
        for (const [label, value] of [["双方有效", s.comparable], ["数值不同", s.changed],
            ["缺失／记录变化", s.missing_changed + s.old_only + s.new_only], ["新版新增日期", s.new_date], ["容差内微差", s.within_tolerance]]) {
            const card = document.createElement("div"), title = document.createElement("span"), number = document.createElement("strong");
            title.textContent = label; number.textContent = value.toLocaleString("zh-CN"); card.append(title, number); summary.appendChild(card);
        }
        el("fc-status").textContent = `${m.code} · ${labels[m.factor] || m.factor} · ${m.from} 至 ${m.to} · 共${data.rows.length}个日期`;
        page = 0; renderTable();
    }
    async function compare(event) {
        event?.preventDefault();
        if (!el("fc-form").reportValidity()) return;
        clearResults("正在读取两份库并按股票、日期对齐…");
        request = new AbortController(); const id = ++serial;
        el("fc-run").disabled = true;
        const query = new URLSearchParams({code: el("fc-code").value.trim().toUpperCase(), factor: el("fc-factor").value,
            from: el("fc-from").value, to: el("fc-to").value});
        try {
            const result = await json(`/api/market/factor-compare?${query}`, request.signal);
            if (id !== serial || !dialog.open) return;
            data = result; renderResult();
        } catch (error) {
            if (id === serial && error.name !== "AbortError") {
                el("fc-status").textContent = `无法比较：${error.message}`;
                el("fc-status").classList.add("fc-error");
            }
        } finally { if (id === serial) el("fc-run").disabled = false; }
    }
    opener.addEventListener("click", async () => {
        if (dialog.open) return;
        dialog.showModal(); clearResults("正在加载因子目录…");
        el("fc-code").value = typeof currentCode !== "undefined" ? currentCode : el("code-input").value;
        const today = new Date(), before = new Date(today); before.setDate(before.getDate() - 120);
        const localDate = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
        el("fc-from").value ||= localDate(before); el("fc-to").value ||= localDate(today);
        el("fc-search").value = "";
        const preferred = typeof selectedFactorName !== "undefined" && selectedFactorName ? selectedFactorName : "total_buy_signal";
        const openId = ++openSerial;
        try {
            await loadCatalog();
            if (!dialog.open || openId !== openSerial) return;
            fillFactors(catalog.includes(preferred) ? preferred : "total_buy_signal");
            await compare();
        } catch (error) {
            if (dialog.open && openId === openSerial) { el("fc-status").textContent = `目录加载失败：${error.message}`; el("fc-status").classList.add("fc-error"); }
        }
    });
    el("fc-close").addEventListener("click", () => dialog.close());
    dialog.addEventListener("close", () => { request?.abort(); serial += 1; openSerial += 1; });
    el("fc-form").addEventListener("submit", compare);
    el("fc-search").addEventListener("input", () => { fillFactors(); clearResults("筛选已改变，请选择因子并点击“开始对比”。"); });
    for (const id of ["fc-code", "fc-factor", "fc-from", "fc-to"]) el(id).addEventListener("input", () => clearResults("参数已改变，请点击“开始对比”。"));
    dialog.querySelectorAll("[data-mode]").forEach((button) => button.addEventListener("click", () => { mode = button.dataset.mode; applyMode(); }));
    el("fc-fit").addEventListener("click", () => plot?.timeScale().fitContent());
    el("fc-filter").addEventListener("change", () => { page = 0; renderTable(); });
    el("fc-prev").addEventListener("click", () => { page = Math.max(0, page - 1); renderTable(); });
    el("fc-next").addEventListener("click", () => { page += 1; renderTable(); });
})();
