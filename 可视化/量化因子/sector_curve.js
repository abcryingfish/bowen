(() => {
    const toggle = document.getElementById("sector-curve-toggle");
    const status = document.getElementById("sector-curve-status");
    const colors = ["#ffc857", "#55c8e8", "#de91d9", "#98d378"];
    const lines = new Map();
    let enabled = false;
    let context = "";
    let requestKey = "";
    let controller;

    function reset() {
        controller?.abort();
        requestKey = "";
        for (const line of lines.values()) chart.removeSeries(line);
        lines.clear();
        status.replaceChildren();
        status.removeAttribute("title");
    }

    function timeKey(seconds, interval) {
        // 主图行情使用 UTC 字段编码交易所的本地时钟。
        const iso = new Date(seconds * 1000).toISOString();
        return iso.slice(0, interval === "1min" ? 16 : 10).replace(/[-T:]/g, "");
    }

    async function sync() {
        const stock = currentCode;
        const interval = currentInterval;
        const nextContext = stock + "/" + interval;
        if (nextContext !== context) {
            reset();
            context = nextContext;
        }
        if (!enabled) return;
        const range = getBarsCacheTimeRange();
        if (!range || !/^\d{6}\.(SH|SZ|BJ)$/.test(stock)) {
            reset();
            status.textContent = range ? "仅适用于个股" : "等待个股行情";
            return;
        }
        const key = [context, range.fromTs, range.toTs, barsCache.length, Math.floor(Date.now() / 60000)].join("|");
        if (requestKey === key) return;
        requestKey = key;
        controller?.abort();
        controller = new AbortController();
        const { signal } = controller;
        const isCurrent = () => !signal.aborted && stock === currentCode && interval === currentInterval;
        if (!lines.size) status.textContent = "读取同花顺 881 行业…";
        try {
            const params = new URLSearchParams({
                stock, interval, from: timeKey(range.fromTs, "1day"), to: timeKey(range.toTs, "1day"),
            });
            const response = await fetch("/ths-881/curves?" + params, { signal });
            const result = await response.json();
            if (!isCurrent()) return;
            if (!response.ok) throw new Error(result.error || "板块行情请求失败");
            const labels = [];
            const active = new Set();
            const dates = barsCache.map(bar => ({ time: toChartTime(bar.time), key: timeKey(bar.time, interval) }));
            result.items.forEach((item, index) => {
                const color = colors[index % colors.length];
                let lastValue;
                const points = dates.map(({ time, key }) => {
                    const value = item.closes[key];
                    if (!Number.isFinite(value)) return { time };
                    lastValue = value;
                    return { time, value };
                });
                if (lastValue !== undefined) {
                    active.add(item.code);
                    if (!lines.has(item.code)) {
                        const line = chart.addSeries(LightweightCharts.LineSeries, {
                            priceScaleId: "sector-" + item.code, color, lineWidth: 2,
                            priceLineVisible: false, lastValueVisible: false,
                        });
                        line.priceScale().applyOptions({ scaleMargins: { top: 0.08, bottom: 0.26 } });
                        lines.set(item.code, line);
                    }
                    lines.get(item.code).setData(points);
                }
                const label = document.createElement("span");
                label.style.color = color;
                const valueText = lastValue === undefined ? "区间暂无行情" : lastValue.toFixed(2) + " 点";
                label.textContent = item.name + " · " + (item.failedYears.length && lastValue === undefined ? "行情读取失败" : valueText);
                if (item.failedYears.length && lastValue !== undefined) label.textContent += "（部分行情读取失败）";
                label.title = item.code + ".THS · 成分快照 " + result.asOf + " · 指数独立刻度";
                if (labels.length) labels.push("　");
                labels.push(label);
            });
            for (const [code, line] of lines) {
                if (!active.has(code)) {
                    chart.removeSeries(line);
                    lines.delete(code);
                }
            }
            status.replaceChildren(...(labels.length ? labels : ["暂无同花顺 881 行业归属"]));
        } catch (error) {
            if (!isCurrent()) return;
            reset();
            status.textContent = "板块曲线读取失败";
            status.title = error.message;
        }
    }

    toggle.addEventListener("click", () => {
        enabled = !enabled;
        toggle.setAttribute("aria-pressed", String(enabled));
        toggle.classList.toggle("param-traverse-toggle-on", enabled);
        status.hidden = !enabled;
        if (enabled) void sync();
        else reset();
    });
    candlestickSeries.subscribeDataChanged(() => { void sync(); });
})();
